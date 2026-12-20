import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import httpx
import pyotp
import pytest
from conftest import ApiTestContext
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import account_actions
from app.core.config import get_settings
from app.core.security import PasswordService, utc_now
from app.models.account_action_token import AccountActionToken
from app.models.enums import RoleCode
from app.models.homework import Homework
from app.models.lesson import Lesson, LessonParticipant
from app.models.mfa import MfaChallenge, UserTotp
from app.models.profile import Profile
from app.models.role_profiles import StudentProfile, TeacherProfile
from app.models.user import User
from app.services.email import EmailService

pytestmark = [pytest.mark.asyncio, pytest.mark.postgresql]
PASSWORD = "Synthetic-only-stage2!"
NEW_PASSWORD = "Synthetic-new-stage2!"
ORIGIN = {"Origin": "http://testserver"}
AUTH = "/api/v1/auth"


async def make_user(
    context: ApiTestContext, role: RoleCode = RoleCode.STUDENT, *, verified: bool = True
) -> User:
    user = User(
        email=f"stage2-{uuid4().hex}@example.com", role=role, is_active=True,
        password_hash=PasswordService().hash(PASSWORD),
        email_verified_at=utc_now() if verified else None,
    )
    user.profile = Profile(first_name="Synthetic", last_name="Account", timezone="UTC")
    if role == RoleCode.TEACHER:
        user.teacher_profile = TeacherProfile()
    elif role == RoleCode.STUDENT:
        user.student_profile = StudentProfile()
    context.session.add(user)
    await context.session.commit()
    return user


async def enroll(context: ApiTestContext, user: User) -> pyotp.TOTP:
    key = get_settings().totp_encryption_key
    assert key is not None
    secret = pyotp.random_base32()
    context.session.add(UserTotp(
        user_id=user.id, enabled_at=utc_now(),
        encrypted_secret=Fernet(key.get_secret_value().encode()).encrypt(secret.encode()).decode(),
    ))
    await context.session.commit()
    return pyotp.TOTP(secret)


async def api_login(context: ApiTestContext, user: User) -> dict[str, str]:
    result = await context.client.post(f"{AUTH}/login", json={
        "email": user.email, "password": PASSWORD,
    })
    assert result.status_code == 200 and result.json().get("access_token")
    return {
        "Authorization": f"Bearer {result.json()['access_token']}",
        "X-CSRF-Token": context.client.cookies["takt_csrf"],
    }


async def admin_login(context: ApiTestContext, user: User, code: str) -> httpx.Response:
    return await context.client.post(
        "/admin/login", headers=ORIGIN,
        data={"username": user.email, "password": PASSWORD, "code": code},
    )


async def test_admin_requires_mfa_origin_and_server_side_logout(
    api_context: ApiTestContext
) -> None:
    user = await make_user(api_context, RoleCode.ADMIN)
    client = api_context.client
    assert (await client.get("/admin/")).status_code == 302
    login_page = await client.get("/admin/login")
    assert login_page.headers["referrer-policy"] == "same-origin"
    assert (await client.get("/health")).headers["referrer-policy"] == "no-referrer"
    unconfigured = await admin_login(api_context, user, "000000")
    assert unconfigured.status_code == 400
    totp = await enroll(api_context, user)
    body = {"username": user.email, "password": PASSWORD, "code": totp.now()}
    assert (await client.post("/admin/login", data=body)).status_code == 403
    opaque_origin = await client.post("/admin/login", headers={"Origin": "null"}, data=body)
    assert opaque_origin.status_code == 403
    assert (await client.post(
        "/admin/login", headers={"Origin": "http://untrusted.invalid"}, data=body,
    )).status_code == 403
    signed_in = await admin_login(api_context, user, totp.now())
    assert signed_in.status_code == 302
    cookie = signed_in.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/admin" in cookie
    session = client.cookies["takt_admin"]
    assert (await client.get("/admin/logout")).status_code == 200
    assert (await client.get("/admin/")).status_code == 200
    assert (await client.post("/admin/logout")).status_code == 403
    assert (await client.post("/admin/logout", headers=ORIGIN)).status_code == 303
    revoked = await client.get("/admin/", headers={"Cookie": f"takt_admin={session}"})
    assert revoked.status_code == 302


async def test_admin_login_limit_returns_retry_after(api_context: ApiTestContext) -> None:
    user = await make_user(api_context, RoleCode.ADMIN)
    for _ in range(get_settings().login_rate_limit):
        assert (await admin_login(api_context, user, "000000")).status_code == 400
    limited = await admin_login(api_context, user, "000000")
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0


@pytest.mark.parametrize("event", ["password", "deactivate", "role", "email", "mfa"])
async def test_admin_session_revocation(api_context: ApiTestContext, event: str) -> None:
    user = await make_user(api_context, RoleCode.ADMIN)
    totp = await enroll(api_context, user)
    client = api_context.client
    assert (await admin_login(api_context, user, totp.now())).status_code == 302
    version = user.auth_version
    if event in {"password", "mfa"}:
        # Use the normal service paths inside the same rollback-only PostgreSQL session.
        from app.core.security import TokenService
        from app.schemas.auth import ChangePasswordRequest
        from app.services.auth import AuthService

        settings = get_settings()
        service = AuthService(
            session=api_context.session, settings=settings,
            passwords=PasswordService(), tokens=TokenService(settings),
        )
        if event == "password":
            await service.change_password(user.id, ChangePasswordRequest.model_validate(
                {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
            ))
        else:
            from app.core.exceptions import ForbiddenError

            next_code = totp.at(utc_now() + timedelta(seconds=30))
            with pytest.raises(ForbiddenError):
                await service.mfa.disable(user.id, PASSWORD, next_code)
            await api_context.session.refresh(user)
            await service.mfa.regenerate(
                user.id, PASSWORD, next_code
            )
    else:
        if event == "deactivate":
            user.is_active = False
        elif event == "role":
            user.role = RoleCode.STUDENT
        else:
            user.email = f"changed-{uuid4().hex}@example.com"
        await api_context.session.commit()
    await api_context.session.refresh(user)
    assert user.auth_version == version + 1
    assert (await client.get("/admin/")).status_code == 302


async def test_admin_can_deactivate_but_cannot_delete_account(api_context: ApiTestContext) -> None:
    admin = await make_user(api_context, RoleCode.ADMIN)
    student = await make_user(api_context)
    teacher = await make_user(api_context, RoleCode.TEACHER)
    lesson = Lesson(
        teacher_id=teacher.id, title="Synthetic lesson", starts_at=utc_now(), duration_minutes=45,
        participants=[LessonParticipant(student_id=student.id)],
    )
    homework = Homework(
        teacher_id=teacher.id, student_id=student.id, title="Synthetic homework",
        due_at=utc_now(), idempotency_key=uuid4(), request_fingerprint="a" * 64,
    )
    api_context.session.add_all([lesson, homework])
    await api_context.session.commit()
    membership_key = (lesson.id, student.id)
    homework_id = homework.id
    old_headers = await api_login(api_context, student)
    totp = await enroll(api_context, admin)
    assert (await admin_login(api_context, admin, totp.now())).status_code == 302
    client = api_context.client
    delete_url = f"/admin/user/delete?pks={student.id}"
    assert (await client.delete(delete_url)).status_code == 403
    assert (await client.delete(delete_url, headers=ORIGIN)).status_code == 403
    edit_url = f"/admin/user/edit/{student.id}"
    form = {"email": student.email}
    assert (await client.post(edit_url, data=form)).status_code == 403
    assert (await client.post(edit_url, data=form, headers=ORIGIN)).status_code in {302, 303}
    await api_context.session.refresh(student)
    assert not student.is_active and student.profile is not None
    assert await api_context.session.get(LessonParticipant, membership_key) is not None
    assert await api_context.session.get(Homework, homework_id) is not None
    assert (await client.get("/api/v1/me", headers=old_headers)).status_code == 401
    edits = {"first_name": "Synthetic", "last_name": "Account", "timezone": "Invalid/Zone"}
    rejected = await client.post(f"/admin/profile/edit/{student.id}", data=edits, headers=ORIGIN)
    assert rejected.status_code == 400
    assert "Unknown IANA timezone." in rejected.text
    await api_context.session.refresh(student.profile)
    assert student.profile.timezone == "UTC"


@pytest.fixture
def mailbox(api_context: ApiTestContext, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    links: list[str] = []

    @asynccontextmanager
    async def session_factory() -> AsyncIterator[AsyncSession]:
        yield api_context.session

    async def send(_service: EmailService, *_args: str) -> None:
        links.extend(re.findall(r"#token=([\w-]+)", " ".join(_args)))

    monkeypatch.setattr(account_actions, "session_factory", session_factory)
    monkeypatch.setattr(EmailService, "send", send)
    return links


async def test_verify_requires_owner_and_csrf_and_consumes_token(
    api_context: ApiTestContext, mailbox: list[str]
) -> None:
    owner = await make_user(api_context, verified=False)
    other = await make_user(api_context, verified=False)
    client = api_context.client
    owner_headers = await api_login(api_context, owner)
    requested = await client.post(f"{AUTH}/email-verification/request", headers=owner_headers)
    assert requested.status_code == 204 and len(mailbox) == 1
    body = {"token": mailbox[0], "current_password": PASSWORD}
    path = f"{AUTH}/email-verification/confirm"
    other_headers = await api_login(api_context, other)
    assert (await client.post(path, headers=other_headers, json=body)).status_code == 400
    await api_context.session.refresh(owner)
    owner_headers = await api_login(api_context, owner)
    assert (await client.post(
        path, headers={"Authorization": owner_headers["Authorization"]}, json=body,
    )).status_code == 403
    assert (await client.post(path, headers=owner_headers, json=body)).status_code == 204
    assert (await client.post(path, headers=owner_headers, json=body)).status_code == 400
    me = await client.get("/api/v1/me", headers=owner_headers)
    assert me.status_code == 200 and me.json()["email_verified_at"]


async def test_reset_is_neutral_for_admin_and_unknown_and_revokes_old_sessions(
    api_context: ApiTestContext, mailbox: list[str]
) -> None:
    owner = await make_user(api_context)
    owner_id, owner_email = owner.id, owner.email
    admin = await make_user(api_context, RoleCode.ADMIN)
    client = api_context.client
    first = await api_login(api_context, owner)
    second = await api_login(api_context, owner)
    totp = await enroll(api_context, owner)
    challenge = await client.post(f"{AUTH}/login", json={
        "email": owner.email, "password": PASSWORD,
    })
    request_path = f"{AUTH}/password-reset/request"
    confirm_path = f"{AUTH}/password-reset/confirm"
    responses = [
        await client.post(request_path, json={"email": email})
        for email in (owner_email, admin.email, "missing-stage2@example.com")
    ]
    assert {response.status_code for response in responses} == {200}
    assert responses[0].json() == responses[1].json() == responses[2].json()
    assert len(mailbox) == 1
    body = {"token": mailbox[0], "new_password": NEW_PASSWORD}
    assert (await client.post(confirm_path, json=body)).status_code == 204
    assert (await client.post(confirm_path, json=body)).status_code == 400
    for auth in (first, second):
        assert (await client.get("/api/v1/me", headers=auth)).status_code == 401
    assert (await client.post(f"{AUTH}/mfa/verify", json={
        "challenge": challenge.json()["challenge"], "code": totp.now(),
    })).status_code == 401
    pending = await api_context.session.scalar(
        select(MfaChallenge).where(MfaChallenge.user_id == owner_id)
    )
    assert pending is not None and pending.consumed_at is not None
    login = await client.post(f"{AUTH}/login", json={
        "email": owner_email, "password": NEW_PASSWORD,
    })
    assert login.status_code == 200 and login.json()["mfa_required"] is True


async def test_reset_rejects_expired_or_replaced_links(
    api_context: ApiTestContext, mailbox: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await make_user(api_context)
    owner_id = owner.id
    client = api_context.client
    monkeypatch.setattr(get_settings(), "account_action_resend_seconds", 1)
    requested = await client.post(f"{AUTH}/password-reset/request", json={"email": owner.email})
    assert requested.status_code == 200
    from app.services.account_actions import AccountActionService

    service = AccountActionService(api_context.session, get_settings(), PasswordService())
    issued = await service.issue(owner_id, "password_reset")
    assert issued is not None
    confirm = f"{AUTH}/password-reset/confirm"
    assert (await client.post(confirm, json={
        "token": mailbox[0], "new_password": NEW_PASSWORD,
    })).status_code == 400
    active = await api_context.session.scalar(select(AccountActionToken).where(
        AccountActionToken.user_id == owner_id, AccountActionToken.revoked_at.is_(None)
    ))
    assert active is not None
    active.created_at = utc_now() - timedelta(hours=1)
    active.expires_at = utc_now() - timedelta(minutes=1)
    await api_context.session.commit()
    rejected = await client.post(confirm, json={"token": issued[1], "new_password": NEW_PASSWORD})
    assert rejected.status_code == 400
