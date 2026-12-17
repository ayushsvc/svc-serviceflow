import smtplib
from email.message import EmailMessage
from types import SimpleNamespace

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.services import email as email_service


class FakeSMTP:
    def __init__(self):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def ehlo(self):
        self.calls.append(("ehlo",))

    def starttls(self, **kwargs):
        self.calls.append(("starttls", kwargs))

    def login(self, username, password):
        self.calls.append(("login", username, password))

    def send_message(self, message):
        self.calls.append(("send", message["To"]))


def test_send_email_uses_starttls_and_authentication(monkeypatch):
    smtp = FakeSMTP()
    monkeypatch.setattr(
        email_service,
        "get_settings",
        lambda: SimpleNamespace(
            smtp_use_ssl=False,
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_starttls=True,
            smtp_username="svc-user",
            smtp_password=SecretStr("svc-password"),
        ),
    )
    monkeypatch.setattr(email_service.smtplib, "SMTP", lambda *_args, **_kwargs: smtp)
    monkeypatch.setattr(email_service.ssl, "create_default_context", lambda: "tls-context")
    message = EmailMessage()
    message["To"] = "user@example.com"

    email_service.send_email(message)

    assert [call[0] for call in smtp.calls] == ["ehlo", "starttls", "ehlo", "login", "send"]
    assert smtp.calls[3] == ("login", "svc-user", "svc-password")
    assert smtp.calls[4] == ("send", "user@example.com")


def test_authenticated_smtp_requires_a_tls_mode():
    with pytest.raises(ValidationError, match="Authenticated SMTP requires STARTTLS or SSL"):
        Settings(
            jwt_secret="test-secret",
            debug=True,
            smtp_username="svc-user",
            smtp_password="svc-password",
        )


def test_send_email_strict_raises_while_send_email_logs_non_fatal(monkeypatch, caplog):
    def failing_smtp(*_args, **_kwargs):
        raise smtplib.SMTPConnectError(421, b"SMTP unreachable")

    monkeypatch.setattr(
        email_service,
        "get_settings",
        lambda: SimpleNamespace(
            smtp_use_ssl=False,
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_starttls=False,
            smtp_username=None,
            smtp_password=None,
        ),
    )
    monkeypatch.setattr(email_service.smtplib, "SMTP", failing_smtp)
    msg = EmailMessage()
    msg["To"] = "user@example.com"

    with pytest.raises(smtplib.SMTPConnectError):
        email_service.send_email_strict(msg)

    with caplog.at_level("WARNING", logger="app.services.email"):
        email_service.send_email(msg)
    assert "SMTP email dispatch failed (non-fatal)" in caplog.text


@pytest.mark.asyncio
async def test_issue_invitation_surfaces_503_when_smtp_fails(monkeypatch):
    from unittest.mock import AsyncMock
    from app.api import auth

    fake_redis = AsyncMock()
    fake_redis.eval = AsyncMock(return_value=1)
    fake_redis.aclose = AsyncMock()
    monkeypatch.setattr(auth.Redis, "from_url", lambda *_a, **_kw: fake_redis)
    monkeypatch.setattr(auth, "send_email", auth._default_send_email)

    def fail_strict(_msg):
        raise smtplib.SMTPException("SMTP rejected message")

    monkeypatch.setattr(auth, "send_email_strict", fail_strict)
    user = SimpleNamespace(id=1, name="Test", email="test@example.com", profile=SimpleNamespace(name="Requester"))

    with pytest.raises(auth.HTTPException) as exc_info:
        await auth._issue_invitation(user)
    assert exc_info.value.status_code == 503
    assert "Invitation email could not be sent" in exc_info.value.detail


@pytest.mark.asyncio
async def test_send_associated_notifications_delay_schedules_in_process_when_dummy_celery(monkeypatch):
    from app.workers import tasks

    called: list[tuple[int, int | None, str, bool]] = []

    async def fake_associated(ticket_id: int, actor_id: int | None, event: str, *, include_private: bool = False) -> int:
        called.append((ticket_id, actor_id, event, include_private))
        return 1

    monkeypatch.setattr(tasks, "_send_associated_notifications", fake_associated)
    task = tasks.send_associated_notifications.delay(7, 3, "updated", include_private=True)
    assert task is not None
    await task
    assert called == [(7, 3, "updated", True)]
