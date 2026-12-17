"""Synthetic clamd protocol outcomes; no executable test payloads."""

import asyncio
import struct
from io import BytesIO

import pytest
from fastapi import UploadFile

from app.storage.antivirus import AntivirusUnavailable, scan_attachment


@pytest.mark.asyncio
@pytest.mark.parametrize(("reply", "expected"), [
    (b"stream: OK\0", True),
    (b"stream: Synthetic verdict FOUND\0", False),
    (b"INSTREAM size limit exceeded. ERROR\0", None),
    (b"", None),
])
async def test_scanner_stream_and_definitive_verdict(reply: bytes, expected: bool | None) -> None:
    payload = b"Only a safe synthetic text fixture."
    seen = []

    async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            assert await reader.readexactly(10) == b"zINSTREAM\0"
            size = struct.unpack("!I", await reader.readexactly(4))[0]
            seen.append(await reader.readexactly(size))
            assert await reader.readexactly(4) == bytes(4)
            writer.write(reply)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    upload = UploadFile(BytesIO(payload))
    async with await asyncio.start_server(accept, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        if expected is None:
            with pytest.raises(AntivirusUnavailable):
                await scan_attachment(upload, "127.0.0.1", port)
        else:
            assert await scan_attachment(upload, "127.0.0.1", port) is expected
    assert seen == [payload] and await upload.read() == payload
