import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from conftest import ApiTestContext
from sqlalchemy.ext.asyncio import AsyncSession
from test_stage2_accounts import AUTH, NEW_PASSWORD, PASSWORD, api_login, make_user

from app.api.routes import account_actions
from app.api.routes.homework import get_homework_storage
from app.core.config import get_settings
from app.core.security import utc_now
from app.main import app
from app.models.enums import RoleCode
from app.storage.s3 import S3Storage

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.postgresql,
    pytest.mark.skipif(
        os.environ.get("TAKT_STAGE2_TRANSPORT_SMOKE") != "1",
        reason="Requires dedicated local Mailpit and RustFS services",
    ),
]


async def test_real_mailpit_verify_reset_and_notification(
    api_context: ApiTestContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    assert settings.app_env == "test" and settings.smtp_host == "127.0.0.1"
    assert settings.smtp_port == 25252
    user = await make_user(api_context, verified=False)
    auth = await api_login(api_context, user)
    client = api_context.client

    @asynccontextmanager
    async def session_factory() -> AsyncIterator[AsyncSession]:
        yield api_context.session

    monkeypatch.setattr(account_actions, "session_factory", session_factory)
    async with httpx.AsyncClient(base_url="http://127.0.0.1:18060") as mailpit:
        async def message(subject: str) -> dict:
            response = await mailpit.get("/api/v1/messages")
            response.raise_for_status()
            match = next(
                item for item in response.json()["messages"]
                if item["Subject"].startswith(subject)
                and any(to["Address"] == user.email for to in item["To"])
            )
            result = await mailpit.get(f"/api/v1/message/{match['ID']}")
            result.raise_for_status()
            return result.json()

        requested = await client.post(f"{AUTH}/email-verification/request", headers=auth)
        assert requested.status_code == 204
        verify_mail = await message("Подтверждение электронной почты")
        verify = re.search(r"#token=([\w-]+)", verify_mail["Text"])
        assert verify is not None
        confirmed = await client.post(f"{AUTH}/email-verification/confirm", headers=auth, json={
            "token": verify.group(1), "current_password": PASSWORD,
        })
        assert confirmed.status_code == 204
        request = await client.post(f"{AUTH}/password-reset/request", json={"email": user.email})
        assert request.status_code == 200
        reset_mail = await message("Восстановление пароля")
        reset = re.search(r"#token=([\w-]+)", reset_mail["Text"])
        assert reset is not None
        result = await client.post(f"{AUTH}/password-reset/confirm", json={
            "token": reset.group(1), "new_password": NEW_PASSWORD,
        })
        assert result.status_code == 204
        notice = await message("Ваш пароль изменён")
        assert NEW_PASSWORD not in notice["Text"] and "#token=" not in notice["Text"]


async def test_real_rustfs_homework_attachment_keeps_original_bytes(
    api_context: ApiTestContext,
) -> None:
    settings = get_settings()
    assert settings.app_env == "test" and settings.s3_endpoint_url == "http://127.0.0.1:19060"
    assert settings.s3_bucket == "takt-stage2-only"
    storage = S3Storage(settings)
    app.dependency_overrides[get_homework_storage] = lambda: storage
    teacher = await make_user(api_context, RoleCode.TEACHER)
    student = await make_user(api_context)
    client = api_context.client
    teacher_auth = await api_login(api_context, teacher)
    invite = await client.post("/api/v1/invitations", headers=teacher_auth, json={})
    assert invite.status_code == 201
    student_auth = await api_login(api_context, student)
    connected = await client.post("/api/v1/connections/accept", headers=student_auth, json={
        "code": invite.json()["code"],
    })
    assert connected.status_code == 200
    data = b"Stage 2 synthetic attachment"
    response = await client.post(
        "/api/v1/homework", headers={**teacher_auth, "Idempotency-Key": str(uuid4())},
        data={
            "student_id": str(student.id), "title": "Synthetic assignment",
            "due_at": (utc_now() + timedelta(days=1)).isoformat(),
        },
        files=[("files", ("synthetic.txt", data, "text/plain"))],
    )
    assert response.status_code == 201
    result = response.json()
    downloaded = await client.get(
        f"/api/v1/homework/{result['id']}/attachments/{result['attachments'][0]['id']}/download",
        headers=student_auth,
    )
    assert downloaded.status_code == 200 and downloaded.content == data
