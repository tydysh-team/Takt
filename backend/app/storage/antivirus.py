"""Fail-closed ClamAV streaming adapter for validated attachments."""

import asyncio
import struct
from contextlib import suppress

from fastapi import UploadFile


class AntivirusUnavailable(Exception):
    """The scanner could not provide a definitive verdict."""


async def scan_attachment(
    upload: UploadFile, host: str, port: int, *, deadline_seconds: float = 10.0,
) -> bool:
    """Return a definitive clean or blocked verdict without retaining the file."""
    writer: asyncio.StreamWriter | None = None
    try:
        async with asyncio.timeout(deadline_seconds):
            reader, writer = await asyncio.open_connection(host, port, limit=1024)
            writer.write(b"zINSTREAM\0")
            while chunk := await upload.read(64 * 1024):
                writer.write(struct.pack("!I", len(chunk)) + chunk)
                await writer.drain()
            writer.write(struct.pack("!I", 0))
            await writer.drain()
            result = (await reader.readuntil(b"\0"))[:-1]
            if result == b"stream: OK":
                return True
            if result.startswith(b"stream: ") and result.endswith(b" FOUND"):
                return False
            raise AntivirusUnavailable()
    except (OSError, EOFError, TimeoutError, asyncio.LimitOverrunError) as exc:
        raise AntivirusUnavailable() from exc
    finally:
        if writer is not None:
            writer.close()
            with suppress(OSError, TimeoutError):
                async with asyncio.timeout(1):
                    await writer.wait_closed()
        await upload.seek(0)
