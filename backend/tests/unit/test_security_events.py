import json
from uuid import uuid4

import httpx
import pytest
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from app.core import security_events
from app.core.security_events import SecurityEventsMiddleware, identify


@pytest.mark.asyncio
async def test_rate_limit_has_safe_correlation_and_nonblocking_notification(monkeypatch):
    subject = uuid4()
    family = uuid4()
    emitted = []
    signals = []

    async def limited(scope: Scope, receive: Receive, send: Send) -> None:
        identify(actor=subject, session=family)
        await Response(status_code=429)(scope, receive, send)

    monkeypatch.setattr(
        security_events.logger, "log",
        lambda _level, _template, data: emitted.append(json.loads(data)),
    )
    middleware = SecurityEventsMiddleware(
        limited, api_prefix="/api/v1", key=b"fixture", alert=lambda *signal: signals.append(signal)
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=middleware), base_url="http://testserver"
    ) as client:
        response = await client.post("/api/v1/auth/login", headers={"X-Request-ID": "untrusted"})
    correlation = response.headers["X-Request-ID"]
    assert correlation != "untrusted"
    alert = emitted[0]
    assert alert["event_code"] == "rate_limited"
    assert alert["request_id"] == correlation
    assert len(alert["actor_id"]) == len(alert["session_id"]) == 32
    assert str(subject) not in json.dumps(alert)
    assert str(family) not in json.dumps(alert)
    assert signals == [("rate_limited", correlation)]
