"""Revoke account credentials inside the transaction holding the user row."""

from collections.abc import Iterator
from datetime import datetime
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.dml import Update

from app.models.account_action_token import AccountActionToken
from app.models.mfa import MfaChallenge, UserTotp
from app.models.refresh_session import RefreshSession
from app.models.user import User


def revocation_statements(user_id: UUID, now: datetime) -> Iterator[Update]:
    yield (
        update(RefreshSession)
        .where(RefreshSession.user_id == user_id, RefreshSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    yield (
        update(AccountActionToken)
        .where(
            AccountActionToken.user_id == user_id,
            AccountActionToken.used_at.is_(None),
            AccountActionToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    yield (
        update(MfaChallenge)
        .where(MfaChallenge.user_id == user_id, MfaChallenge.consumed_at.is_(None))
        .values(consumed_at=now)
    )
    yield (
        update(UserTotp)
        .where(UserTotp.user_id == user_id, UserTotp.pending_secret.is_not(None))
        .values(pending_secret=None, pending_expires_at=None)
    )


async def revoke_account_access(session: AsyncSession, user: User, now: datetime) -> None:
    user.auth_version += 1
    for statement in revocation_statements(user.id, now):
        await session.execute(statement)
