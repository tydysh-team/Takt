"""Hold one PostgreSQL lease for the local production security controls."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

logger = logging.getLogger(__name__)
# Dedicated namespace, distinct from domain transaction locks.
LOCK = {"component": 168752, "purpose": 1}


async def _discard(connection: AsyncConnection) -> None:
    try:
        # A connection with a session lock must never return to the shared pool.
        await connection.invalidate()
    finally:
        await connection.close()


async def _take(engine: AsyncEngine, available: asyncio.Event) -> AsyncConnection:
    async with asyncio.timeout(3):
        connection = await engine.connect()
        try:
            got_lock = await connection.scalar(
                text("SELECT pg_try_advisory_lock(:component, :purpose)"), LOCK
            )
            if not got_lock:
                raise RuntimeError("One production worker is already registered for Takt")
            await connection.rollback()
            driver = (await connection.get_raw_connection()).driver_connection
            assert driver is not None
            driver.add_termination_listener(lambda _: available.clear())
        except BaseException:
            await _discard(connection)
            raise
    available.set()
    return connection


async def _watch(
    engine: AsyncEngine, connection: AsyncConnection, available: asyncio.Event,
) -> None:
    current: AsyncConnection | None = connection
    try:
        while True:
            await asyncio.sleep(1)
            if current is None:
                try:
                    current = await _take(engine, available)
                except Exception as exc:
                    logger.debug("Production lease still unavailable (%s)", type(exc).__name__)
                else:
                    logger.info("Production worker recovered the PostgreSQL lease")
                continue
            try:
                if not available.is_set():
                    raise RuntimeError("Connection closed")
                async with asyncio.timeout(2):
                    await current.execute(text("SELECT 1"))
                    await current.rollback()
            except Exception:
                available.clear()
                logger.warning("Production worker lost the PostgreSQL lease")
                await _discard(current)
                current = None
    finally:
        available.clear()
        if current is not None:
            await _discard(current)


@asynccontextmanager
async def production_worker(engine: AsyncEngine) -> AsyncIterator[asyncio.Event]:
    """Accept traffic only while the worker holds its exclusive database lease."""
    available = asyncio.Event()
    connection = await _take(engine, available)
    watcher = asyncio.create_task(_watch(engine, connection, available))
    try:
        yield available
    finally:
        available.clear()
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher
        if not connection.closed:
            await _discard(connection)
