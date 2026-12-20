"""Production singleton contract on an explicitly isolated PostgreSQL."""

import pytest
from conftest import require_test_database_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.worker_lease import production_worker

pytestmark = [pytest.mark.asyncio, pytest.mark.postgresql]


async def test_worker_lease_excludes_second_process_and_can_be_reacquired() -> None:
    first = create_async_engine(require_test_database_url())
    second = create_async_engine(require_test_database_url())
    try:
        async with production_worker(first) as available:
            assert available.is_set()
            with pytest.raises(RuntimeError, match="already registered"):
                async with production_worker(second):
                    pytest.fail("A concurrent worker acquired the lease")
            assert available.is_set()
        async with production_worker(second) as available:
            assert available.is_set()
    finally:
        await first.dispose()
        await second.dispose()
