import hashlib
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from sqladmin import Admin, ModelView
from sqladmin.authentication import AuthenticationBackend
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from app.api.dependencies.auth import get_rate_limiter
from app.core.config import Settings, get_settings
from app.core.exceptions import MfaConfigurationError
from app.core.rate_limit import RateLimitKeyFactory, RateLimitRule
from app.core.security import PasswordService, utc_now
from app.core.security_events import identify, security_event, set_admin_action
from app.core.timezones import validate_timezone
from app.db.session import engine, session_factory
from app.models.admin_session import AdminSession
from app.models.enums import RoleCode
from app.models.mfa import UserTotp
from app.models.profile import Profile
from app.models.refresh_session import RefreshSession
from app.models.teacher_invitation import TeacherInvitation
from app.models.teacher_student_relation import TeacherStudentRelation
from app.models.user import User
from app.repositories.users import UserRepository
from app.services.mfa import MfaService

ADMIN_SESSION_SECONDS = 8 * 60 * 60


def _session_digest(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


class AdminAuthentication(AuthenticationBackend):
    def __init__(
        self,
        *,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        passwords: PasswordService,
    ) -> None:
        super().__init__(
            secret_key=settings.admin_session_secret.get_secret_value(),
            session_cookie="takt_admin",
            max_age=ADMIN_SESSION_SECONDS,
            same_site="strict",
            path="/admin",
            https_only=settings.secure_cookies,
        )
        self._settings = settings
        self._sessions = sessions
        self._passwords = passwords

    def set_session_factory(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        """Allow PostgreSQL tests to share their rollback-only connection."""
        self._sessions = sessions

    async def login(self, request: Request) -> bool:
        form = await request.form()
        email = str(form.get("username", "")).strip().lower()
        identify(actor=email)
        password = str(form.get("password", ""))
        code = str(form.get("code", "")).strip()
        settings = self._settings
        keys = RateLimitKeyFactory(settings.rate_limit_hmac_key.get_secret_value())
        ip = keys.for_ip(request.client.host if request.client else "unknown")
        window = settings.rate_limit_window_seconds
        limit = await get_rate_limiter().check_all(
            RateLimitRule("admin:ip", ip, settings.login_rate_limit, window),
            RateLimitRule("admin:account", keys.for_user(email), settings.login_rate_limit, window),
        )
        if not limit.allowed:
            request.state.admin_retry_after = limit.retry_after
            return False
        if not email or len(email) > 320 or not password or len(password) > 128 or len(code) > 32:
            return False
        async with self._sessions() as session:
            user = await UserRepository(session).get_by_email(email, for_update=True)
            if user is None or user.role != RoleCode.ADMIN:
                self._passwords.verify_dummy(password)
                return False
            if (
                not self._passwords.verify(user.password_hash, password)
                or not user.is_active
            ):
                return False
            identify(actor=user.id)
            mfa = MfaService(session, settings, self._passwords)
            try:
                if not await mfa.verify_admin_factor(user, code):
                    security_event("mfa_verification", "admin", "denied", "invalid_factor")
                    return False
            except MfaConfigurationError:
                security_event("mfa_verification", "admin", "failure", "factor_unavailable")
                return False
            if self._passwords.needs_rehash(user.password_hash):
                user.password_hash = self._passwords.hash(password)
            now = utc_now()
            old = request.session.get("admin_token")
            stale = or_(
                AdminSession.expires_at <= now, AdminSession.auth_version != user.auth_version
            )
            if isinstance(old, str):
                stale = or_(stale, AdminSession.token_digest == _session_digest(old))
            await session.execute(
                delete(AdminSession).where(AdminSession.user_id == user.id, stale)
            )
            raw = secrets.token_urlsafe(32)
            session.add(AdminSession(
                token_digest=_session_digest(raw), user_id=user.id, auth_version=user.auth_version,
                expires_at=now + timedelta(seconds=ADMIN_SESSION_SECONDS),
            ))
            await session.commit()
            request.session.clear()
            request.session["admin_token"] = raw
            identify(session=_session_digest(raw))
            security_event("mfa_verification", "admin", "success", "factor_verified")
            return True

    async def logout(self, request: Request) -> bool:
        raw = request.session.get("admin_token")
        if isinstance(raw, str):
            async with self._sessions() as session:
                await session.execute(
                    delete(AdminSession).where(AdminSession.token_digest == _session_digest(raw))
                )
                await session.commit()
        request.session.clear()
        return True

    async def authenticate(self, request: Request) -> bool:
        raw = request.session.get("admin_token")
        if not isinstance(raw, str):
            request.session.clear()
            return False
        async with self._sessions() as session:
            user = await session.scalar(
                select(User)
                .join(AdminSession, AdminSession.user_id == User.id)
                .join(UserTotp, UserTotp.user_id == User.id)
                .where(
                    AdminSession.token_digest == _session_digest(raw),
                    AdminSession.expires_at > utc_now(),
                    AdminSession.auth_version == User.auth_version,
                    User.role == RoleCode.ADMIN,
                    User.is_active.is_(True),
                    UserTotp.enabled_at.is_not(None),
                )
            )
            authenticated = user is not None
            if user is not None:
                identify(actor=user.id, session=_session_digest(raw))
        if not authenticated:
            request.session.clear()
        return authenticated


class TaktAdmin(Admin):
    async def login(self, request: Request) -> Response:
        response = await super().login(request)
        retry_after = getattr(request.state, "admin_retry_after", None)
        if isinstance(retry_after, int):
            response.status_code = 429
            response.headers["Retry-After"] = str(retry_after)
        return response

    async def logout(self, request: Request) -> Response:
        if not await admin_authentication.authenticate(request):
            return RedirectResponse(request.url_for("admin:login"), status_code=303)
        if request.method == "POST":
            await admin_authentication.logout(request)
            return RedirectResponse(request.url_for("admin:login"), status_code=303)
        return await self.templates.TemplateResponse(request, "sqladmin/logout.html")


class UserAdmin(ModelView, model=User):
    name = "User"
    name_plural = "Users"
    can_create = False
    can_delete = False
    column_list = [
        User.id,
        User.email,
        User.role,
        User.is_active,
        User.email_verified_at,
        User.created_at,
        User.updated_at,
    ]
    column_details_list = column_list
    form_columns = [User.email, User.is_active]

    async def after_model_change(
        self, data: dict[str, Any], model: User, is_created: bool, request: Request
    ) -> None:
        if data.get("is_active") is False:
            set_admin_action("admin_deactivated_account")


class ProfileAdmin(ModelView, model=Profile):
    name = "Profile"
    name_plural = "Profiles"
    can_create = False
    can_delete = False
    column_list = [
        Profile.user_id,
        Profile.first_name,
        Profile.last_name,
        Profile.middle_name,
        Profile.timezone,
        Profile.created_at,
        Profile.updated_at,
    ]
    column_details_list = [*column_list, Profile.bio]
    form_columns = [
        Profile.first_name, Profile.last_name, Profile.middle_name, Profile.bio, Profile.timezone
    ]

    async def on_model_change(
        self, data: dict[str, Any], model: Profile, is_created: bool, request: Request
    ) -> None:
        if "timezone" in data:
            data["timezone"] = validate_timezone(data["timezone"])


class RelationAdmin(ModelView, model=TeacherStudentRelation):
    name = "Teacher-student relation"
    name_plural = "Teacher-student relations"
    can_create = False
    column_list = [
        TeacherStudentRelation.id,
        TeacherStudentRelation.teacher_id,
        TeacherStudentRelation.student_id,
        TeacherStudentRelation.status,
        TeacherStudentRelation.created_at,
        TeacherStudentRelation.deactivated_at,
    ]
    column_details_list = [*column_list, TeacherStudentRelation.teacher_note]
    form_columns = [TeacherStudentRelation.teacher_note]


class InvitationAdmin(ModelView, model=TeacherInvitation):
    name = "Teacher invitation"
    name_plural = "Teacher invitations"
    can_create = False
    can_edit = False
    column_list = [
        TeacherInvitation.id,
        TeacherInvitation.teacher_id,
        TeacherInvitation.created_at,
        TeacherInvitation.expires_at,
        TeacherInvitation.used_at,
        TeacherInvitation.used_by_student_id,
        TeacherInvitation.revoked_at,
    ]
    column_details_list = column_list


class RefreshSessionAdmin(ModelView, model=RefreshSession):
    name = "Refresh session"
    name_plural = "Refresh sessions"
    can_create = False
    can_edit = False
    column_list = [
        RefreshSession.id,
        RefreshSession.user_id,
        RefreshSession.family_id,
        RefreshSession.created_at,
        RefreshSession.last_used_at,
        RefreshSession.expires_at,
        RefreshSession.revoked_at,
    ]
    column_details_list = column_list


settings = get_settings()
admin_authentication = AdminAuthentication(
    settings=settings,
    sessions=session_factory,
    passwords=PasswordService(),
)


def setup_admin(app: FastAPI) -> Admin:
    admin = TaktAdmin(
        app,
        engine,
        title="Takt Administration",
        base_url="/admin",
        templates_dir=str(Path(__file__).parent / "templates"),
        authentication_backend=admin_authentication,
    )
    admin.admin.router.routes.append(Route("/logout", admin.logout, methods=["POST"]))
    for view in (
        UserAdmin,
        ProfileAdmin,
        RelationAdmin,
        InvitationAdmin,
        RefreshSessionAdmin,
    ):
        admin.add_view(view)
    return admin
