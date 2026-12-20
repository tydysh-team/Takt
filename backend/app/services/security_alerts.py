"""Bounded best-effort delivery of security signals to a configured operator."""

import asyncio
import smtplib
import time

from app.core.config import Settings
from app.core.security_events import security_event
from app.services.email import EmailService


class SecurityAlerts:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.pending: asyncio.Queue[tuple[str, str]] = asyncio.Queue(maxsize=8)
        self.next_after: dict[str, float] = {}

    def enqueue(self, code: str, request_id: str) -> None:
        if not self.settings.security_alert_recipient:
            return
        now = time.monotonic()
        if now >= self.next_after.get(code, 0):
            self.next_after[code] = now + 60
            if self.pending.full():
                security_event(
                    "notification_dropped", "alerts", "failure", "queue_full", request_id=request_id
                )
            else:
                self.pending.put_nowait((code, request_id))

    async def deliver(self) -> None:
        recipient = self.settings.security_alert_recipient
        if not recipient:
            return
        service = EmailService(self.settings)
        while True:
            code, request_id = await self.pending.get()
            try:
                await service.send(
                    recipient, "Takt security alert", "Событие безопасности",
                    f"{code} · {request_id}",
                )
            except (OSError, smtplib.SMTPException, ValueError):
                security_event(
                    "notification_failed", "alerts", "failure", code, request_id=request_id
                )
            else:
                security_event(
                    "notification_delivered", "alerts", "success", code, request_id=request_id
                )
            finally:
                self.pending.task_done()
