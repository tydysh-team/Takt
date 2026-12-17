import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import (
    AuthenticationRequiredError,
    CurrentPasswordInvalidError,
    InvalidCredentialsError,
    PasswordUnchangedError,
    RefreshReplayError,
)
from app.core.security import AccessToken, PasswordService, TokenService, utc_now
from app.core.security_events import identify, security_event, set_reason
from app.models.enums import RoleCode
from app.models.profile import Profile
from app.models.refresh_session import RefreshSession
from app.models.role_profiles import StudentProfile, TeacherProfile
from app.models.user import User
from app.repositories.refresh_sessions import RefreshSessionRepository
from app.repositories.users import UserRepository
from app.schemas.auth import ChangePasswordRequest, LoginRequest, RegisterRequest
from app.services.mfa import MfaChallengeResult, MfaService
from app.services.session_revocation import revoke_account_access


@dataclass(frozen=True, slots=True)
class LoginResult:
    access_token: AccessToken
    refresh_token: str
    csrf_token: str


class AuthService:
    def __init__(
        self,
        *,
        session: AsyncSession,
        settings: Settings,
        passwords: PasswordService,
        tokens: TokenService,
    ) -> None:
        self._session = session
        self._settings = settings
        self._passwords = passwords
        self._tokens = tokens
        self._users = UserRepository(session)
        self._refresh_sessions = RefreshSessionRepository(session)
        self.mfa = MfaService(session, settings, passwords)

    async def register(self, payload: RegisterRequest) -> None:
        password_hash = await asyncio.to_thread(
            self._passwords.hash, payload.password.get_secret_value()
        )
        statement = (
            insert(User)
            .values(email=str(payload.email).strip().lower(), password_hash=password_hash,
                    role=payload.role)
            .on_conflict_do_nothing(constraint="uq_users_email")
            .returning(User.id)
        )
        try:
            user_id = (await self._session.execute(statement)).scalar_one_or_none()
            if user_id is not None:
                self._session.add(Profile(
                    user_id=user_id, first_name=payload.first_name, last_name=payload.last_name,
                    middle_name=payload.middle_name, timezone=payload.timezone,
                ))
                if payload.role == RoleCode.TEACHER:
                    self._session.add(TeacherProfile(user_id=user_id))
                else:
                    self._session.add(StudentProfile(user_id=user_id))
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise

    async def login(self, payload: LoginRequest) -> LoginResult | MfaChallengeResult:
        email = str(payload.email).strip().lower()
        identify(actor=email)
        raw_password = payload.password.get_secret_value()
        try:
            user = await self._users.get_by_email(email, for_update=True)
            if user is None:
                self._passwords.verify_dummy(raw_password)
                raise InvalidCredentialsError()
            identify(actor=user.id)
            if not self._passwords.verify(user.password_hash, raw_password):
                raise InvalidCredentialsError()
            if not user.is_active:
                raise InvalidCredentialsError()

            if self._passwords.needs_rehash(user.password_hash):
                user.password_hash = self._passwords.hash(raw_password)

            result: LoginResult | MfaChallengeResult
            if await self.mfa.is_enabled(user.id):
                result = self.mfa.create_challenge(user.id)
                set_reason("mfa_required")
            else:
                result = self._new_login_result(user)
            await self._session.commit()
        except InvalidCredentialsError:
            await self._session.rollback()
            raise
        except Exception:
            await self._session.rollback()
            raise
        return result

    async def verify_mfa_login(self, challenge: str, code: str) -> LoginResult:
        try:
            user = await self.mfa.verify_challenge(challenge, code)
            identify(actor=user.id)
            result = self._new_login_result(user)
            await self._session.commit()
            return result
        except Exception:
            await self._session.rollback()
            raise

    async def refresh(self, raw_refresh_token: str) -> LoginResult:
        token_hash = self._tokens.digest_refresh_token(raw_refresh_token)
        failure: AuthenticationRequiredError | None = None
        result: LoginResult | None = None

        try:
            refresh_session = await self._refresh_sessions.get_by_token_hash(
                token_hash,
            )
            if refresh_session is None:
                raise AuthenticationRequiredError()

            # Serialize token rotation with password changes and logins for this user.
            await self._users.get_by_id(refresh_session.user_id, for_update=True)
            refresh_session = await self._refresh_sessions.get_by_token_hash(
                token_hash,
                for_update=True,
            )
            if refresh_session is None:
                raise AuthenticationRequiredError()

            identify(actor=refresh_session.user_id, session=refresh_session.family_id)
            now = utc_now()
            if refresh_session.revoked_at is not None:
                await self._refresh_sessions.revoke_family(refresh_session.family_id, now)
                failure = RefreshReplayError()
            elif refresh_session.expires_at <= now or not refresh_session.user.is_active:
                refresh_session.revoked_at = now
                refresh_session.last_used_at = now
                failure = AuthenticationRequiredError()
            else:
                refresh_session.revoked_at = now
                refresh_session.last_used_at = now
                result = self._new_login_result(
                    refresh_session.user,
                    family_id=refresh_session.family_id,
                    now=now,
                )
            await self._session.commit()
        except AuthenticationRequiredError:
            await self._session.rollback()
            raise
        except Exception:
            await self._session.rollback()
            raise

        if failure is not None:
            if isinstance(failure, RefreshReplayError):
                security_event("session_replay_revoked", "auth", "denied", "invalid_rotation")
            raise failure
        if result is None:
            raise AuthenticationRequiredError()
        return result

    async def logout(self, raw_refresh_token: str | None) -> None:
        if raw_refresh_token is None:
            return
        token_hash = self._tokens.digest_refresh_token(raw_refresh_token)
        now = utc_now()
        try:
            refresh_session = await self._refresh_sessions.get_by_token_hash(token_hash)
            if refresh_session is not None:
                identify(actor=refresh_session.user_id, session=refresh_session.family_id)
                # Match refresh's user-first lock order. A rotation in flight can
                # finish, but it must not escape revocation of this family.
                await self._users.get_by_id(refresh_session.user_id, for_update=True)
                await self._refresh_sessions.revoke_family(refresh_session.family_id, now)
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise

    async def change_password(self, user_id: UUID, payload: ChangePasswordRequest) -> None:
        try:
            user = await self._users.get_by_id(user_id, for_update=True)
            if user is None or not user.is_active:
                raise AuthenticationRequiredError()
            current_password = payload.current_password.get_secret_value()
            if not self._passwords.verify(user.password_hash, current_password):
                raise CurrentPasswordInvalidError()
            new_password = payload.new_password.get_secret_value()
            if new_password == current_password:
                raise PasswordUnchangedError()

            now = utc_now()
            user.password_hash = self._passwords.hash(new_password)
            await revoke_account_access(self._session, user, now)
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise

    def _new_login_result(
        self,
        user: User,
        *,
        family_id: UUID | None = None,
        now: datetime | None = None,
    ) -> LoginResult:
        current_time = now or utc_now()
        session_family_id = family_id or uuid4()
        identify(actor=user.id, session=session_family_id)
        raw_refresh_token = self._tokens.generate_refresh_token()
        refresh_session = RefreshSession(
            user_id=user.id,
            token_hash=self._tokens.digest_refresh_token(raw_refresh_token),
            family_id=session_family_id,
            created_at=current_time,
            last_used_at=current_time,
            expires_at=current_time + timedelta(days=self._settings.refresh_token_ttl_days),
        )
        self._refresh_sessions.add(refresh_session)
        return LoginResult(
            access_token=self._tokens.create_access_token(
                user_id=user.id,
                role=user.role,
                family_id=session_family_id,
                auth_version=user.auth_version,
                now=current_time,
            ),
            refresh_token=raw_refresh_token,
            csrf_token=self._tokens.generate_csrf_token(),
        )
