"""Single-use account actions serialized on the owning user row."""

import hashlib
import secrets
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import (
    AccountActionInvalidError,
    AuthenticationRequiredError,
    CurrentPasswordInvalidError,
)
from app.core.security import PasswordService, utc_now
from app.core.security_events import identify
from app.models.account_action_token import AccountActionToken
from app.models.enums import RoleCode
from app.repositories.users import UserRepository
from app.services.session_revocation import revoke_account_access


def digest(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


class AccountActionService:
    def __init__(self, session: AsyncSession, settings: Settings, passwords: PasswordService):
        self.session = session
        self.settings = settings
        self.passwords = passwords
        self.users = UserRepository(session)

    async def issue(
        self, user_id: UUID, purpose: str, *, expected_email: str | None = None
    ) -> tuple[str, str] | None:
        try:
            user = await self.users.get_by_id(user_id, for_update=True)
            if user is None or not user.is_active:
                raise AuthenticationRequiredError()
            if expected_email is not None and user.email != expected_email:
                await self.session.rollback()
                return None
            if purpose == "email_verification" and user.email_verified_at is not None:
                await self.session.rollback()
                return None
            if purpose == "password_reset" and (
                user.email_verified_at is None or user.role == RoleCode.ADMIN
            ):
                await self.session.rollback()
                return None
            now = utc_now()
            await self.session.execute(
                update(AccountActionToken)
                .where(
                    AccountActionToken.user_id == user_id,
                    AccountActionToken.purpose == purpose,
                    AccountActionToken.used_at.is_(None),
                    AccountActionToken.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            raw = secrets.token_urlsafe(32)
            self.session.add(
                AccountActionToken(
                    user_id=user_id,
                    purpose=purpose,
                    token_hash=digest(raw),
                    email_snapshot=user.email,
                    created_at=now,
                    expires_at=now
                    + (
                        timedelta(hours=24)
                        if purpose == "email_verification"
                        else timedelta(minutes=30)
                    ),
                    attempts=0,
                )
            )
            await self.session.commit()
            return user.email, raw
        except Exception:
            await self.session.rollback()
            raise

    async def confirm(
        self,
        raw: str,
        purpose: str,
        *,
        user_id: UUID | None = None,
        current_password: str | None = None,
        new_password: str | None = None,
    ) -> str:
        try:
            token = await self.session.scalar(
                select(AccountActionToken).where(
                    AccountActionToken.token_hash == digest(raw),
                    AccountActionToken.purpose == purpose,
                )
            )
            if token is None or (user_id is not None and token.user_id != user_id):
                raise AccountActionInvalidError()
            user = await self.users.get_by_id(token.user_id, for_update=True)
            token = await self.session.scalar(
                select(AccountActionToken)
                .where(AccountActionToken.id == token.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            now = utc_now()
            if (
                user is None
                or not user.is_active
                or token is None
                or token.used_at is not None
                or token.revoked_at is not None
                or token.expires_at <= now
                or token.attempts >= 5
                or token.email_snapshot != user.email
            ):
                raise AccountActionInvalidError()
            identify(actor=user.id)
            if purpose == "email_verification":
                if (
                    user_id != user.id or current_password is None
                    or user.email_verified_at is not None
                ):
                    raise AccountActionInvalidError()
                if not self.passwords.verify(user.password_hash, current_password):
                    token.attempts += 1
                    await self.session.commit()
                    raise CurrentPasswordInvalidError()
                user.email_verified_at = now
            else:
                if (
                    user.email_verified_at is None or new_password is None
                    or user.role == RoleCode.ADMIN
                ):
                    raise AccountActionInvalidError()
                user.password_hash = self.passwords.hash(new_password)
                # Flush consumption first so revocation affects only the remaining links.
                token.used_at = now
                await self.session.flush()
                await revoke_account_access(self.session, user, now)
                await self.session.commit()
                return user.email
            token.used_at = now
            await self.session.execute(
                update(AccountActionToken)
                .where(
                    AccountActionToken.user_id == user.id,
                    AccountActionToken.id != token.id,
                    AccountActionToken.used_at.is_(None),
                    AccountActionToken.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            await self.session.commit()
            return user.email
        except Exception:
            await self.session.rollback()
            raise
