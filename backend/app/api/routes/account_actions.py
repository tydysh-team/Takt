"""Email verification and password recovery HTTP entry points."""

import logging
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import (
    enforce_rate_limit,
    get_current_active_user,
    get_password_service,
    get_rate_limiter,
    get_token_service,
    validate_csrf,
)
from app.core.config import Settings, get_settings
from app.core.exceptions import RateLimitExceededError
from app.core.rate_limit import RateLimiter, RateLimitKeyFactory, RateLimitRule
from app.core.security import PasswordService, TokenService
from app.core.security_events import identify
from app.db.session import get_db_session, session_factory
from app.models.enums import RoleCode
from app.models.user import User
from app.repositories.users import UserRepository
from app.schemas.auth import (
    EmailVerificationConfirmRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
)
from app.services.account_actions import AccountActionService
from app.services.email import EmailService, send_safely

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["Authentication"])
NEUTRAL = (
    "Если восстановление доступно для указанного аккаунта, "
    "вы получите письмо со ссылкой для сброса пароля."
)


async def _limit(
    request: Request, settings: Settings, limiter: RateLimiter, scope: str, subject: str
) -> int:
    keys = RateLimitKeyFactory(settings.rate_limit_hmac_key.get_secret_value())
    ip = keys.for_ip(request.client.host if request.client else "unknown")
    key = keys.for_user(subject)
    result = await limiter.check_all(
        RateLimitRule("account-action:request:ip", ip, settings.account_action_ip_limit, 60),
        RateLimitRule(f"{scope}:resend", key, 1, settings.account_action_resend_seconds),
        RateLimitRule(f"{scope}:hour", key, settings.account_action_hourly_limit, 3600),
    )
    if not result.allowed:
        raise RateLimitExceededError(retry_after=result.retry_after)
    return result.next_allowed_after


async def _reset_email(email: str, settings: Settings) -> None:
    try:
        async with session_factory() as session:
            user = await UserRepository(session).get_by_email(email)
            if (
                user is None or not user.is_active or user.email_verified_at is None
                or user.role == RoleCode.ADMIN
            ):
                return
            result = await AccountActionService(session, settings, PasswordService()).issue(
                user.id, "password_reset", expected_email=email
            )
        if result is not None:
            recipient, raw = result
            url = f"{str(settings.frontend_public_url).rstrip('/')}/reset-password#token={raw}"
            await send_safely(
                EmailService(settings),
                recipient,
                "Восстановление пароля — Takt",
                "Восстановление пароля",
                "Вы запросили ссылку для восстановления пароля.",
                "Восстановить пароль",
                url,
                "Ссылка действительна 30 минут. Если вы не запрашивали восстановление, "
                "проигнорируйте письмо.",
            )
    except Exception:
        logger.warning("Password reset request failed")


@router.post("/email-verification/request")
async def request_verification(
    request: Request,
    background: BackgroundTasks,
    user: Annotated[User, Depends(get_current_active_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    tokens: Annotated[TokenService, Depends(get_token_service)],
    passwords: Annotated[PasswordService, Depends(get_password_service)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
) -> Response:
    validate_csrf(request, settings, tokens)
    if user.email_verified_at is not None:
        return Response(
            status_code=204,
            headers={"Cache-Control": "no-store", "X-Resend-After": "0"},
        )
    cooldown = await _limit(request, settings, limiter, "email-verification", str(user.id))
    result = await AccountActionService(session, settings, passwords).issue(
        user.id, "email_verification"
    )
    if result is not None:
        recipient, raw = result
        url = f"{str(settings.frontend_public_url).rstrip('/')}/verify-email#token={raw}"
        background.add_task(
            send_safely,
            EmailService(settings),
            recipient,
            "Подтверждение электронной почты — Takt",
            "Подтверждение электронной почты",
            "Вы запросили подтверждение адреса электронной почты.",
            "Подтвердить почту",
            url,
            "Ссылка действительна 24 часа. Если вы не запрашивали подтверждение, "
            "проигнорируйте письмо.",
        )
    return Response(
        status_code=204,
        headers={
            "Cache-Control": "no-store",
            "X-Resend-After": str(cooldown),
        },
    )


@router.post("/email-verification/confirm")
async def confirm_verification(
    payload: EmailVerificationConfirmRequest,
    request: Request,
    user: Annotated[User, Depends(get_current_active_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    tokens: Annotated[TokenService, Depends(get_token_service)],
    passwords: Annotated[PasswordService, Depends(get_password_service)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
) -> Response:
    validate_csrf(request, settings, tokens)
    await enforce_rate_limit(
        request=request,
        scope="email-verification:confirm:ip",
        limit=20,
        settings=settings,
        limiter=limiter,
    )
    await AccountActionService(session, settings, passwords).confirm(
        payload.token,
        "email_verification",
        user_id=user.id,
        current_password=payload.current_password.get_secret_value(),
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/password-reset/request")
async def request_reset(
    payload: PasswordResetRequest,
    request: Request,
    response: Response,
    background: BackgroundTasks,
    settings: Annotated[Settings, Depends(get_settings)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
) -> dict[str, str]:
    email = str(payload.email).strip().lower()
    identify(actor=email)
    cooldown = await _limit(request, settings, limiter, "password-reset", email)
    response.headers["X-Resend-After"] = str(cooldown)
    background.add_task(_reset_email, email, settings)
    return {"message": NEUTRAL}


@router.post("/password-reset/confirm")
async def confirm_reset(
    payload: PasswordResetConfirmRequest,
    request: Request,
    background: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    passwords: Annotated[PasswordService, Depends(get_password_service)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
) -> Response:
    await enforce_rate_limit(
        request=request,
        scope="password-reset:confirm:ip",
        limit=20,
        settings=settings,
        limiter=limiter,
    )
    recipient = await AccountActionService(session, settings, passwords).confirm(
        payload.token, "password_reset", new_password=payload.new_password.get_secret_value()
    )
    background.add_task(
        send_safely,
        EmailService(settings),
        recipient,
        "Ваш пароль изменён — Takt",
        "Пароль изменён",
        "Ваш пароль успешно изменён. Предыдущие сессии завершены.",
        "",
        "",
        "Если это были не вы, обратитесь за помощью.",
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
