"""Structured security events with generated correlation and keyed pseudonyms."""

import hashlib
import hmac
import json
import logging
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.exc import DBAPIError
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("takt.security")

AUTH_EVENTS = {
    "/auth/login": "login",
    "/auth/mfa/verify": "mfa_verification",
    "/auth/mfa/setup": "mfa_setup",
    "/auth/mfa/confirm": "mfa_changed",
    "/auth/mfa/disable": "mfa_changed",
    "/auth/mfa/backup-codes/regenerate": "mfa_changed",
    "/auth/refresh": "session_refresh",
    "/auth/logout": "session_logout",
    "/auth/change-password": "password_changed",
    "/auth/email-verification/confirm": "email_verified",
    "/auth/password-reset/request": "password_reset_requested",
    "/auth/password-reset/confirm": "password_reset_confirmed",
}


@dataclass(slots=True)
class EventContext:
    key: bytes
    request_id: str
    alert: Callable[[str, str], None]
    actor: str | None = None
    session: str | None = None
    reason: str | None = None
    admin_action: str | None = None


current_event: ContextVar[EventContext | None] = ContextVar("takt_security_event", default=None)


def _pseudonym(key: bytes, kind: str, value: str | UUID) -> str:
    return hmac.new(key, f"audit:{kind}:{value}".encode(), hashlib.sha256).hexdigest()[:32]


def identify(*, actor: UUID | str | None = None, session: UUID | str | None = None) -> None:
    context = current_event.get()
    if context is not None:
        if actor is not None:
            context.actor = _pseudonym(context.key, "actor", actor)
        if session is not None:
            context.session = _pseudonym(context.key, "session", session)


def set_reason(reason: str) -> None:
    if (context := current_event.get()) is not None:
        context.reason = reason


def set_admin_action(action: str) -> None:
    if (context := current_event.get()) is not None:
        context.admin_action = action


def security_event(
    code: str, component: str, result: str, reason: str, *, request_id: str | None = None,
) -> None:
    """Emit only application-selected codes. Callers must never pass raw request values."""
    context = current_event.get()
    event_levels = {"success": logging.INFO, "denied": logging.WARNING, "retry": logging.WARNING}
    level = event_levels.get(result, logging.ERROR)
    correlation = request_id or (context.request_id if context else uuid4().hex)
    fields = {
        "timestamp": datetime.now(UTC).isoformat(),
        "event_code": code,
        "severity": logging.getLevelName(level),
        "request_id": correlation,
        "actor_id": context.actor if context else None,
        "session_id": context.session if context else None,
        "result": result,
        "component": component,
        "reason_code": reason,
    }
    logger.log(level, "%s", json.dumps(fields, separators=(",", ":"), ensure_ascii=True))
    if context and code in {"rate_limited", "session_replay_revoked", "admin_deactivated_account"}:
        context.alert(code, correlation)


class SecurityEventsMiddleware:
    def __init__(
        self, app: ASGIApp, *, api_prefix: str, key: bytes, alert: Callable[[str, str], None],
    ) -> None:
        self.app = app
        self.api_prefix = api_prefix
        self.key = key
        self.alert = alert

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        context = EventContext(self.key, uuid4().hex, self.alert)
        reset = current_event.set(context)
        scope.setdefault("state", {})["security_request_id"] = context.request_id

        async def message_with_event(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = context.request_id
                self.record_response(scope, message["status"], context)
            await send(message)

        try:
            await self.app(scope, receive, message_with_event)
        except Exception as exc:
            if isinstance(exc, (DBAPIError, ConnectionError, TimeoutError)):
                security_event("database_failed", "postgresql", "failure", "database_error")
            security_event("unexpected_exception", "api", "failure", "internal_error")
            raise
        finally:
            current_event.reset(reset)

    def record_response(self, scope: Scope, status: int, context: EventContext) -> None:
        path: str = scope["path"]
        if status == 429:
            security_event("rate_limited", "api", "denied", "budget_exhausted")
        elif status in (401, 403):
            security_event("authorization_denied", "api", "denied", f"http_{status}")

        if scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}:
            return
        route = path.removeprefix(self.api_prefix) if path.startswith(self.api_prefix + "/") else ""
        code = AUTH_EVENTS.get(route)
        component = "auth"
        if path == "/admin/login":
            code, component = "admin_login", "admin"
        elif path == "/admin/logout":
            code, component = "admin_logout", "admin"
        elif path.startswith("/admin/"):
            code, component = context.admin_action or "admin_mutation", "admin"
        if code:
            success = status < 400 and (code != "admin_logout" or context.session is not None)
            reason = context.reason if success and context.reason else f"http_{status}"
            security_event(code, component, "success" if success else "denied", reason)
            if success and context.reason == "recovery_code":
                security_event("recovery_used", component, "success", "recovery_code")
            if success and code == "session_logout" and context.session is None:
                return
            if success and code in {
                "session_logout", "admin_logout", "password_changed",
                "password_reset_confirmed", "mfa_changed", "admin_deactivated_account",
            }:
                security_event("session_revoked", component, "success", code)
