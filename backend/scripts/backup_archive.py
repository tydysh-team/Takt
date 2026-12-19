"""Seal and validate a paired Takt backup using an operator-provided age identity."""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from backup_storage import verified_manifest

REQUIRED = {"postgres.dump", "SHA256SUMS.txt", "objects/manifest.json"}
OPTIONAL = {"database-invariants.txt"}


def allowed(name: str) -> bool:
    return name in REQUIRED | OPTIONAL or bool(re.fullmatch(r"objects/[0-9]{8}\.bin", name))


def assert_external_key(path: Path, tree: Path) -> None:
    if path.resolve(strict=True).is_relative_to(tree.resolve()):
        raise ValueError("Keep the identity or recipient list outside the backup directory")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_pair(root: Path) -> None:
    hashes = (root / "SHA256SUMS.txt").read_text(encoding="utf-8-sig")
    match = re.search(r"^([0-9a-fA-F]{64}) +[*]?postgres[.]dump\s*$", hashes, re.MULTILINE)
    if not match or digest(root / "postgres.dump") != match.group(1).lower():
        raise ValueError("Database dump hash mismatch")
    verified_manifest(root / "objects")


def seal(source: Path, recipients: Path, destination: Path) -> None:
    """Stream a constrained tar directly into age and publish the completed ciphertext."""
    assert_external_key(recipients, source)
    if destination.resolve().is_relative_to(source.resolve()):
        raise ValueError("Place ciphertext outside the plaintext backup directory")
    object_files = source.joinpath("objects")
    if object_files.is_symlink():
        raise ValueError("The objects directory must not be a symlink")
    inputs = sorted(path for path in source.rglob("*")
                    if allowed(path.relative_to(source).as_posix()))
    if not REQUIRED.issubset({path.relative_to(source).as_posix() for path in inputs}):
        raise ValueError("The paired backup is incomplete")
    if any(not path.is_file() or path.is_symlink() for path in inputs):
        raise ValueError("The backup contains a special file")
    validate_pair(source)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        ciphertext = Path(temp) / "backup.age"
        with subprocess.Popen(
            ["age", "--encrypt", "-R", str(recipients), "-o", str(ciphertext)],
            stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as process:
            assert process.stdin is not None
            try:
                with tarfile.open(fileobj=process.stdin, mode="w|gz") as archive:
                    for path in inputs:
                        archive.add(path, arcname=path.relative_to(source).as_posix(),
                                    recursive=False)
            finally:
                process.stdin.close()
            if process.wait():
                raise RuntimeError("Backup encryption failed")
        os.link(ciphertext, destination)


def unseal(source: Path, identity: Path, destination: Path, expected_digest: str) -> None:
    """Verify a trusted outer digest and the age stream before extracting regular files."""
    assert_external_key(identity, destination)
    if destination.exists():
        raise FileExistsError("Choose a fresh extraction directory")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        root = Path(temp)
        ciphertext = root / "backup.age"
        # Verify the same immutable operator-local copy passed to age.
        with source.open("rb") as inp, ciphertext.open("xb") as out:
            shutil.copyfileobj(inp, out)
        if digest(ciphertext) != expected_digest.lower():
            raise ValueError("Backup ciphertext digest mismatch")
        clear = root / "backup.tar.gz"
        if subprocess.run(
            ["age", "--decrypt", "-i", str(identity), "-o", str(clear), str(ciphertext)],
            stderr=subprocess.DEVNULL, check=False,
        ).returncode:
            raise RuntimeError("Backup authentication or decryption failed")
        extracted = root / "restored"
        extracted.mkdir(mode=0o700)
        names: set[str] = set()
        with tarfile.open(clear, mode="r:gz") as archive:
            for member in archive:
                if not member.isfile() or not allowed(member.name) or member.name in names:
                    raise ValueError("Backup contains an invalid entry")
                names.add(member.name)
                archive.extract(member, extracted, filter="data")
        if not REQUIRED.issubset(names):
            raise ValueError("The paired backup is incomplete")
        validate_pair(extracted)
        extracted.rename(destination)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    encrypt = modes.add_parser("seal")
    encrypt.add_argument("source", type=Path)
    encrypt.add_argument("recipients", type=Path)
    encrypt.add_argument("destination", type=Path)
    decrypt = modes.add_parser("unseal")
    decrypt.add_argument("source", type=Path)
    decrypt.add_argument("identity", type=Path)
    decrypt.add_argument("destination", type=Path)
    decrypt.add_argument("--sha256", required=True)
    args = parser.parse_args()
    if args.action == "seal":
        seal(args.source, args.recipients, args.destination)
        print(digest(args.destination))
    else:
        unseal(args.source, args.identity, args.destination, args.sha256)


if __name__ == "__main__":
    main()
