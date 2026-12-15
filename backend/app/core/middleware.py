from asyncio import Semaphore
from collections.abc import Mapping
from tempfile import SpooledTemporaryFile
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import URL, Headers, MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_response
from app.core.upload_limits import MAX_HOMEWORK_BODY


def _origin(value: str) -> tuple[str, str, int] | None:
    try:
        url = urlsplit(value)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
            return None
        return (url.scheme, url.hostname, url.port or (443 if url.scheme == "https" else 80))
    except ValueError:
        return None


class AdminOriginMiddleware:
    """Protect SQLAdmin writes, including login, logout, and built-in AJAX deletes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope["path"].removeprefix(scope.get("root_path", ""))
            if path == "/admin" or path.startswith("/admin/"):
                safe = scope["method"] in {"GET", "HEAD", "OPTIONS"}
                if safe and "/action/" in path:
                    await Response(status_code=405)(scope, receive, send)
                    return
                if not safe:
                    headers = Headers(scope=scope)
                    origins = headers.getlist("origin")
                    sources = origins or headers.getlist("referer")
                    target = _origin(str(URL(scope=scope)))
                    if (
                        target is None or headers.get("sec-fetch-site") == "cross-site"
                        or len(sources) != 1 or _origin(sources[0]) != target
                    ):
                        await Response(status_code=403)(scope, receive, send)
                        return
        await self.app(scope, receive, send)


class HomeworkBodyLimitMiddleware:
    """Read only a bounded body before FastAPI invokes the multipart parser."""

    def __init__(
        self, app: ASGIApp, *, api_prefix: str, max_bytes: int = MAX_HOMEWORK_BODY
    ) -> None:
        self.app = app
        self.path = f"{api_prefix}/homework"
        self.max_bytes = max_bytes
        self.slots = Semaphore(8)

    def _is_upload(self, scope: Scope) -> bool:
        if scope["type"] != "http" or scope["method"] != "POST":
            return False
        request_path: str = scope["path"]
        path = request_path.removeprefix(scope.get("root_path", "")).rstrip("/")
        if path == self.path:
            return True
        suffix = path.removeprefix(f"{self.path}/")
        return suffix != path and suffix.count("/") == 1 and suffix.endswith("/submissions")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._is_upload(scope):
            await self.app(scope, receive, send)
            return
        too_large = error_response(
            status_code=413, code="request_body_too_large", message="Превышен размер запроса.",
        )
        length = Headers(scope=scope).get("content-length")
        if length is not None and (not length.isascii() or not length.isdecimal()):
            await Response(status_code=400)(scope, receive, send)
            return
        if length is not None and (len(length) > 18 or int(length) > self.max_bytes):
            await too_large(scope, receive, send)
            return
        if self.slots.locked():
            await error_response(
                status_code=503, code="upload_busy", message="Повторите загрузку позже.",
                headers={"Retry-After": "1"},
            )(scope, receive, send)
            return

        async with self.slots:
            with SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b") as spool:
                total = 0
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    total += len(chunk)
                    if total > self.max_bytes:
                        await too_large(scope, receive, send)
                        return
                    await run_in_threadpool(spool.write, chunk)
                    if not message.get("more_body", False):
                        break
                await run_in_threadpool(spool.seek, 0)
                remaining = total
                finished = False

                async def replay() -> Message:
                    nonlocal remaining, finished
                    if finished:
                        return await receive()
                    body = await run_in_threadpool(spool.read, 64 * 1024)
                    remaining -= len(body)
                    finished = remaining == 0
                    return {"type": "http.request", "body": body, "more_body": not finished}

                await self.app(scope, replay, send)


class SecurityHeadersMiddleware:
    """Add browser security headers to every HTTP response."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        enable_hsts: bool = False,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.app = app
        self.enable_hsts = enable_hsts
        self.extra_headers = extra_headers or {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope["path"].removeprefix(scope.get("root_path", ""))
        is_admin = path == "/admin" or path.startswith("/admin/")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                # Browser form navigation needs a same-origin source for AdminOriginMiddleware.
                headers["Referrer-Policy"] = "same-origin" if is_admin else "no-referrer"
                if is_admin or path.startswith("/api/v1/auth/") or path == "/api/v1/me":
                    headers["Cache-Control"] = "no-store"
                headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
                if self.enable_hsts:
                    headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
                for name, value in self.extra_headers.items():
                    headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)
