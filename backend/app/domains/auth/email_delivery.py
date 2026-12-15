import logging
from urllib.parse import urlsplit

import httpx

from app.core.config import settings
from app.domains.admin.health import observe_request


logger = logging.getLogger(__name__)


def can_send() -> bool:
    if not all((settings.password_email_enabled, settings.brevo_api_key, settings.email_sender,
                settings.email_frontend_origin)):
        return False
    try:
        origin = urlsplit(settings.email_frontend_origin)
        local = origin.scheme == "http" and origin.hostname in {"localhost", "127.0.0.1"}
        return (
            bool(origin.hostname) and (origin.scheme == "https" or local)
            and not any((origin.username, origin.password, origin.query, origin.fragment))
            and origin.path in ("", "/")
        )
    except ValueError:
        return False


def send_action(email: str, purpose: str, token: str) -> None:
    if not can_send():
        return
    route, subject = {
        "register": ("verify-email", "Finish creating your StudyPilot account"),
        "reset": ("reset-password", "Reset your StudyPilot password"),
    }[purpose]
    link = f"{settings.email_frontend_origin.rstrip('/')}/{route}#token={token}"
    try:
        with observe_request("brevo"):
            response = httpx.post(
                "https://api.brevo.com/v3/smtp/email",
                headers={"api-key": settings.brevo_api_key.get_secret_value()},
                json={
                    "sender": {"name": "StudyPilot", "email": settings.email_sender},
                    "to": [{"email": email}],
                    "subject": subject,
                    "textContent": f"{subject}:\n\n{link}\n\nThis link expires in 30 minutes. "
                    "If you didn't request it, you can ignore this email.",
                },
                timeout=8,
            )
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        logger.warning("Account email delivery rejected: purpose=%s status=%d", purpose, exc.response.status_code)
    except httpx.RequestError:
        logger.warning("Account email delivery unavailable: purpose=%s", purpose)
