import asyncio

from alembic.config import Config
from sqlalchemy import text

from alembic import command
from app.db.session import engine


async def configure_version_access() -> None:
    async with engine.begin() as connection:
        await connection.execute(
            text("REVOKE INSERT, UPDATE, DELETE ON public.alembic_version FROM takt_runtime")
        )
    await engine.dispose()


if __name__ == "__main__":
    command.upgrade(Config("alembic.ini"), "head")
    asyncio.run(configure_version_access())
