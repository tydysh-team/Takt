"""Export or restore a quiesced homework bucket with a SHA-256 manifest."""

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config

from app.core.config import get_settings


def copy_body(response: Any, file: Path | None = None) -> str:
    """Hash a streamed S3 body and optionally write its bytes."""
    body = response["Body"]
    digest = hashlib.sha256()
    output = file.open("xb") if file else None
    try:
        for chunk in body.iter_chunks(chunk_size=1024 * 1024):
            digest.update(chunk)
            if output is not None:
                output.write(chunk)
    finally:
        body.close()
        if output is not None:
            output.close()
    return digest.hexdigest()


def objects(client: Any, bucket: str) -> set[str]:
    return {
        item["Key"]
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket)
        for item in page.get("Contents", [])
    }


def export(client: Any, bucket: str, root: Path) -> int:
    root.mkdir(exist_ok=False)
    records = []
    for index, key in enumerate(sorted(objects(client, bucket))):
        name = f"{index:08}.bin"
        response = client.get_object(Bucket=bucket, Key=key)
        records.append({
            "key": key,
            "name": name,
            "sha256": copy_body(response, root / name),
            "content_type": response.get("ContentType") or "application/octet-stream",
        })
    (root / "manifest.json").write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    return len(records)


def verified_manifest(root: Path) -> list[dict[str, str]]:
    records: list[dict[str, str]] = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    seen = set()
    for index, item in enumerate(records):
        if item["name"] != f"{index:08}.bin" or item["key"] in seen:
            raise ValueError("Invalid archive object mapping")
        seen.add(item["key"])
        path = root / item["name"]
        if path.is_symlink() or not path.is_file():
            raise ValueError("Archive object must be a regular file")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != item["sha256"]:
                raise ValueError("Local archive object hash mismatch")
    return records


def restore(client: Any, bucket: str, root: Path) -> int:
    records = verified_manifest(root)
    existing = objects(client, bucket)
    if existing - {item["key"] for item in records}:
        raise ValueError("Target contains objects outside the archive")
    for item in records:
        if item["key"] in existing:
            response = client.get_object(Bucket=bucket, Key=item["key"])
            if copy_body(response) != item["sha256"]:
                raise ValueError("Existing target object differs from the archive")
    for item in records:
        if item["key"] not in existing:
            with (root / item["name"]).open("rb") as source:
                client.put_object(
                    Bucket=bucket, Key=item["key"], Body=source,
                    ContentType=item["content_type"], IfNoneMatch="*",
                )
        if copy_body(client.get_object(Bucket=bucket, Key=item["key"])) != item["sha256"]:
            raise ValueError("Restored object hash mismatch")
    return len(records)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("export", "verify", "restore"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--target-bucket")
    args = parser.parse_args()
    if args.mode == "verify":
        print(f"Verified objects: {len(verified_manifest(args.directory))}")
        return
    settings = get_settings()
    if settings.s3_access_key is None or settings.s3_secret_key is None:
        parser.error("Scoped S3 credentials are required")
    if args.mode == "restore" and args.target_bucket != settings.s3_bucket:
        parser.error("Confirm the isolated destination with --target-bucket")
    client = boto3.client(
        "s3", endpoint_url=settings.s3_endpoint_url, region_name=settings.s3_region,
        verify=settings.s3_ca_bundle or True,
        aws_access_key_id=settings.s3_access_key.get_secret_value(),
        aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
        config=Config(s3={"addressing_style": "path"}),
    )
    operation = export if args.mode == "export" else restore
    print(f"Verified archive objects: {operation(client, settings.s3_bucket, args.directory)}")


if __name__ == "__main__":
    main()
