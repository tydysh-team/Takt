import asyncio
import smtplib

import httpx
import pytest
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from app.core.config import Settings
from app.core.middleware import HomeworkBodyLimitMiddleware
from app.core.rate_limit import InMemoryRateLimiter, RateLimitRule
from app.services.email import EmailService, send_safely


@pytest.mark.parametrize(
    "changes",
    [
        {"frontend_public_url": "http://app.example.com"},
        {"frontend_public_url": "https://other.example.com"},
        {"frontend_public_url": "https://app.example.com/path"},
        {"frontend_public_url": "https://app.example.com#fragment"},
        {"frontend_public_url": "https://user@app.example.com"},
        {"smtp_host": "mailpit"},
        {"smtp_starttls": False},
        {"smtp_ssl": True},
        {"smtp_username": "synthetic", "smtp_password": ""},
    ],
)
def test_production_validation_rejects_insecure_delivery(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate(production_settings() | changes)


def production_settings() -> dict[str, object]:
    return {
        "app_env": "production",
        "database_url": "postgresql+asyncpg://review@localhost/review",
        "frontend_public_url": "https://app.example.com",
        "cors_origins": ["https://app.example.com"],
        "smtp_host": "smtp.example.com",
        "smtp_starttls": True,
        "smtp_ssl": False,
        "smtp_username": "",
        "smtp_password": "",
        "totp_encryption_key": None,
        "mfa_backup_hmac_key": None,
        **{
            key: "synthetic-production-check-" + key
            for key in ("jwt_secret_key", "refresh_token_hmac_key", "rate_limit_hmac_key",
                        "invitation_code_secret", "admin_session_secret")
        },
    }


def test_production_validation_accepts_explicit_https_and_smtp_tls() -> None:
    settings = Settings.model_validate(production_settings())
    assert settings.secure_cookies and settings.smtp_starttls
    assert settings.frontend_public_url.host == "app.example.com"


@pytest.mark.asyncio
async def test_smtp_failure_does_not_log_sensitive_arguments(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    service = EmailService(Settings.model_validate(production_settings()))

    def reject(_message: object) -> None:
        raise smtplib.SMTPException("synthetic SMTP response containing sensitive material")

    monkeypatch.setattr(service, "_smtp_send", reject)
    await send_safely(
        service, "synthetic@example.invalid", "Subject", "Heading", "Description",
        "Open", "https://app.example.com/#token=fake-secret",
    )
    assert "Email delivery failed" in caplog.text
    assert all(value not in caplog.text for value in ("sensitive material", "fake-secret", "@"))


@pytest.mark.asyncio
async def test_smtp_retries_transient_response_and_stops_after_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = EmailService(Settings.model_validate(production_settings()))
    responses = iter([451, 421, 250])
    pauses = []

    def transport(_message: object) -> None:
        response = next(responses)
        if response >= 400:
            raise smtplib.SMTPResponseException(response, b"Synthetic retryable failure")

    async def record_pause(delay: float) -> None:
        pauses.append(delay)

    monkeypatch.setattr(service, "_smtp_send", transport)
    monkeypatch.setattr("app.services.email.asyncio.sleep", record_pause)
    await service.send("synthetic@example.invalid", "Subject", "Heading", "Description")
    assert pauses == [1, 3]


@pytest.mark.asyncio
async def test_combined_windows_reject_without_spending_other_budgets() -> None:
    now = 0.0
    limiter = InMemoryRateLimiter(lambda: now)
    rapid = RateLimitRule("resend", "account", 1, 5)
    hourly = RateLimitRule("hour", "account", 2, 60)
    first_ip = RateLimitRule("ip", "first", 1, 10)
    other_ip = RateLimitRule("ip", "second", 1, 10)
    assert (await limiter.check_all(first_ip, rapid, hourly)).allowed
    now = 6.0
    assert (await limiter.check_all(other_ip, rapid, hourly)).allowed
    now = 10.0
    result = await limiter.check_all(first_ip, rapid, hourly)
    assert not result.allowed and result.retry_after == 50
    assert (await limiter.check_all(first_ip)).allowed
    now = 60.0
    assert (await limiter.check_all(first_ip, rapid, hourly)).allowed


@pytest.mark.asyncio
async def test_concurrent_checks_and_bucket_expiry() -> None:
    now = 0.0
    limiter = InMemoryRateLimiter(lambda: now, max_buckets=2)
    first = RateLimitRule("subject", "a", 1, 5)
    results = await asyncio.gather(limiter.check_all(first), limiter.check_all(first))
    assert sorted(result.allowed for result in results) == [False, True]
    assert (await limiter.check_all(RateLimitRule("subject", "b", 1, 5))).allowed
    third = RateLimitRule("subject", "c", 1, 5)
    assert not (await limiter.check_all(third)).allowed
    now = 30.0
    assert (await limiter.check_all(third)).allowed


@pytest.mark.asyncio
async def test_upload_budget_rejects_declared_and_streamed_overflow_before_dispatch() -> None:
    received: list[bytes] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        received.append(await Request(scope, receive).body())
        await Response(status_code=204)(scope, receive, send)

    async def body():
        yield b"abc"
        yield b"de"

    transport = httpx.ASGITransport(
        app=HomeworkBodyLimitMiddleware(app, api_prefix="/api/v1", max_bytes=4)
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        path = "/api/v1/homework"
        assert (await client.post(path, content=b"abcde")).status_code == 413
        assert (await client.post(path, content=body())).status_code == 413
        assert received == []
        assert (await client.post(path, content=b"abcd")).status_code == 204
        assert received == [b"abcd"]
