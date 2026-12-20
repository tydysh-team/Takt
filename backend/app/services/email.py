"""Replaceable email boundary; the current transport uses SMTP."""

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr
from html import escape

from app.core.config import Settings
from app.core.security_events import security_event

logger = logging.getLogger(__name__)


class EmailService:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def send(
        self,
        recipient: str,
        subject: str,
        heading: str,
        description: str,
        action: str | None = None,
        url: str | None = None,
        footer: str = "",
    ) -> None:
        message = EmailMessage()
        message["From"] = formataddr(
            (self.settings.smtp_from_name, self.settings.smtp_from_address)
        )
        message["To"] = recipient
        message["Subject"] = subject
        message["Referrer-Policy"] = "no-referrer"
        lines = ["Takt", heading, description]
        if url:
            lines.extend([action or "Открыть", url])
        if footer:
            lines.append(footer)
        message.set_content("\n\n".join(lines))
        button = (
            '<p><a style="display:inline-block;background:#293b79;color:white;'
            'padding:12px 20px;border-radius:8px;text-decoration:none" '
            f'href="{escape(url, quote=True)}">{escape(action or "Открыть")}</a></p>'
            if url
            else ""
        )
        message.add_alternative(
            '<html><body style="font-family:Arial,sans-serif;color:#20283c;'
            'max-width:560px;margin:32px auto">'
            f'<h1 style="color:#293b79">Takt</h1><h2>{escape(heading)}</h2>'
            f"<p>{escape(description)}</p>"
            f"{button}<p>{escape(footer)}</p></body></html>",
            subtype="html",
        )
        for delay in (1, 3, None):
            try:
                await asyncio.to_thread(self._smtp_send, message)
                return
            except (OSError, smtplib.SMTPException) as exc:
                if delay is None or not _is_transient(exc):
                    raise
                security_event("smtp_delivery_retry", "smtp", "retry", "transient_transport")
                await asyncio.sleep(delay)

    def _smtp_send(self, message: EmailMessage) -> None:
        settings = self.settings
        context = ssl.create_default_context()
        connection: smtplib.SMTP
        if settings.smtp_ssl:
            connection = smtplib.SMTP_SSL(
                settings.smtp_host,
                settings.smtp_port,
                timeout=settings.smtp_timeout_seconds,
                context=context,
            )
        else:
            connection = smtplib.SMTP(
                settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds
            )
        with connection as smtp:
            if settings.smtp_starttls:
                smtp.starttls(context=context)
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
            smtp.send_message(message)


def _is_transient(error: OSError) -> bool:
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return bool(error.recipients) and all(
            400 <= status < 500 for status, _ in error.recipients.values()
        )
    if isinstance(error, smtplib.SMTPResponseException):
        return 400 <= error.smtp_code < 500
    if isinstance(error, (ssl.SSLError, smtplib.SMTPException)):
        return isinstance(error, smtplib.SMTPServerDisconnected)
    return True


async def send_safely(service: EmailService, *args: str) -> None:
    try:
        await service.send(*args)
    except (OSError, smtplib.SMTPException, ValueError):
        logger.warning("Email delivery failed")
        security_event("smtp_delivery_failed", "smtp", "failure", "transport_error")
