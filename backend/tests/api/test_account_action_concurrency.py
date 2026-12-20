import asyncio
from uuid import uuid4

import pytest
from conftest import require_test_database_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.exceptions import AccountActionInvalidError
from app.core.security import PasswordService, utc_now
from app.models.enums import RoleCode
from app.models.user import User
from app.repositories.users import UserRepository
from app.services.account_actions import AccountActionService

pytestmark = [pytest.mark.asyncio, pytest.mark.postgresql]


async def test_stale_identity_edit_preserves_version_advanced_by_reset() -> None:
    engine = create_async_engine(require_test_database_url())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    passwords = PasswordService()
    user = User(
        email=f"qa-stage2-{uuid4().hex}@example.com", role=RoleCode.TEACHER,
        password_hash=passwords.hash("Synthetic-old123!"), email_verified_at=utc_now(),
    )
    try:
        async with sessions() as seed:
            seed.add(user)
            await seed.commit()
        async with sessions() as identity, sessions() as reset:
            stale = await UserRepository(identity).get_by_id(user.id)
            assert stale is not None and stale.auth_version == 0
            service = AccountActionService(reset, get_settings(), passwords)
            issued = await service.issue(user.id, "password_reset")
            assert issued is not None
            await service.confirm(issued[1], "password_reset", new_password="Synthetic-new123!")
            stale.email = f"qa-stage2-new-{uuid4().hex}@example.com"
            await identity.commit()
        async with sessions() as check:
            fresh = await UserRepository(check).get_by_id(user.id)
            assert fresh is not None and fresh.auth_version == 2
            assert fresh.email == stale.email and fresh.email_verified_at is None
            assert passwords.verify(fresh.password_hash, "Synthetic-new123!")
    finally:
        await engine.dispose()


async def test_only_one_reset_can_consume_a_link_in_two_transactions() -> None:
    engine = create_async_engine(require_test_database_url())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    passwords = PasswordService()
    user = User(
        email=f"qa-stage2-{uuid4().hex}@example.com", role=RoleCode.STUDENT,
        password_hash=passwords.hash("Synthetic-old123!"), email_verified_at=utc_now(),
    )
    try:
        async with sessions() as seed:
            seed.add(user)
            await seed.commit()
            issued = await AccountActionService(seed, get_settings(), passwords).issue(
                user.id, "password_reset"
            )
        assert issued is not None
        token = issued[1]

        async def submit(password: str) -> bool:
            async with sessions() as session:
                try:
                    await AccountActionService(session, get_settings(), passwords).confirm(
                        token, "password_reset", new_password=password
                    )
                except AccountActionInvalidError:
                    return False
                return True

        async with asyncio.timeout(10):
            results = await asyncio.gather(submit("Synthetic-A123!"), submit("Synthetic-B123!"))
        assert sorted(results) == [False, True]
        async with sessions() as check:
            fresh = await UserRepository(check).get_by_id(user.id)
            assert fresh is not None and fresh.auth_version == 1
            assert passwords.verify(
                fresh.password_hash, "Synthetic-A123!" if results[0] else "Synthetic-B123!"
            )
    finally:
        await engine.dispose()


async def test_reset_waits_for_an_inflight_identity_edit() -> None:
    engine = create_async_engine(require_test_database_url())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    passwords = PasswordService()
    user = User(
        email=f"qa-stage2-{uuid4().hex}@example.com", role=RoleCode.STUDENT,
        password_hash=passwords.hash("Synthetic-old123!"), email_verified_at=utc_now(),
    )
    try:
        async with sessions() as seed:
            seed.add(user)
            await seed.commit()
            issued = await AccountActionService(seed, get_settings(), passwords).issue(
                user.id, "password_reset"
            )
        assert issued is not None
        token = issued[1]
        started = asyncio.Event()

        async def submit() -> None:
            async with sessions() as reset:
                service = AccountActionService(reset, get_settings(), passwords)
                started.set()
                await service.confirm(token, "password_reset", new_password="Synthetic-new123!")

        async with asyncio.timeout(10), sessions() as identity:
            edited = await UserRepository(identity).get_by_id(user.id)
            assert edited is not None
            edited.email = f"qa-stage2-new-{uuid4().hex}@example.com"
            await identity.flush()
            reset_task = asyncio.create_task(submit())
            try:
                await started.wait()
                await identity.commit()
                with pytest.raises(AccountActionInvalidError):
                    await reset_task
            finally:
                if not reset_task.done():
                    reset_task.cancel()
                    await asyncio.gather(reset_task, return_exceptions=True)
        async with sessions() as check:
            fresh = await UserRepository(check).get_by_id(user.id)
            assert fresh is not None and fresh.auth_version == 1
            assert fresh.email_verified_at is None
            assert passwords.verify(fresh.password_hash, "Synthetic-old123!")
    finally:
        await engine.dispose()
