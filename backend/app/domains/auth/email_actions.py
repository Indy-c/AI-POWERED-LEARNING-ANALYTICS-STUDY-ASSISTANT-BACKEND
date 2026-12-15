import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, EmailStr, Field, SecretStr, StringConstraints
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.domains.auth.model import EmailAction
from app.domains.users.model import User


Purpose = Literal["register", "reset"]
ActionToken = Annotated[SecretStr, Field(min_length=43, max_length=43)]
NewPassword = Annotated[SecretStr, Field(max_length=256)]


class EmailActionStart(BaseModel):
    email: EmailStr
    resend_key: ActionToken | None = None


class EmailLinkCheck(BaseModel):
    token: ActionToken
    purpose: Purpose


class RegistrationFinish(BaseModel):
    verification_token: ActionToken
    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
    password: NewPassword


class PasswordResetFinish(BaseModel):
    token: ActionToken
    new_password: NewPassword


def is_supported_inbox(email: str) -> bool:
    domain = email.rsplit("@", 1)[-1].casefold()
    return len(email.casefold()) <= 255 and not any(domain == suffix or domain.endswith("." + suffix) for suffix in (
        "example.com", "example.org", "example.net", "example", "invalid", "test", "localhost",
    ))


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_action(
    db: Session, email: str, purpose: Purpose, user: User | None = None, *,
    resend_key: str, previous_key: str | None = None,
) -> str | None:
    now = datetime.now(UTC)
    token = secrets.token_urlsafe(32)
    # A database-enforced cooldown applies across requests and worker restarts.
    db.execute(delete(EmailAction).where(EmailAction.expires_at < now - timedelta(days=1)))
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else postgres_insert
    values = {
        "delivery_email": email,
        "token_hash": _digest(token),
        "resend_key_hash": _digest(resend_key),
        "user_id": user.id if user else None,
        "session_version": user.session_version if user else None,
        "created_at": now,
        "expires_at": now + timedelta(minutes=30),
        "used_at": None,
    }
    issued = db.scalar(insert(EmailAction).values(email=email.casefold(), purpose=purpose, **values)
        .on_conflict_do_update(
            index_elements=[EmailAction.email, EmailAction.purpose],
            set_=values,
            where=(EmailAction.created_at <= now - timedelta(minutes=1)) & or_(
                EmailAction.expires_at <= now,
                EmailAction.used_at.is_not(None),
                EmailAction.resend_key_hash == _digest(previous_key) if previous_key else False,
            ),
        ).returning(EmailAction.token_hash))
    db.commit()
    return token if issued else None


def invalid_link() -> HTTPException:
    return HTTPException(
        400,
        detail={"code": "invalid_email_link", "message": "This link is no longer valid. Request a new one."},
        headers={"Cache-Control": "no-store"},
    )


def _unclaimed_action(token: str, purpose: Purpose, now: datetime):
    return (
        EmailAction.token_hash == _digest(token), EmailAction.purpose == purpose,
        EmailAction.expires_at > now, EmailAction.used_at.is_(None),
    )


def check_action(db: Session, token: str, purpose: Purpose) -> None:
    query = select(EmailAction.token_hash).where(*_unclaimed_action(token, purpose, datetime.now(UTC)))
    if purpose == "reset":
        query = query.join(User, User.id == EmailAction.user_id).where(
            User.session_version == EmailAction.session_version,
            User.is_active.is_(True), User.email_verified_at.is_not(None), User.hashed_password.is_not(None),
        )
    else:
        account_exists = select(User.id).where(func.lower(User.email) == EmailAction.email).exists()
        query = query.where(~account_exists)

    if db.scalar(query) is None:
        raise invalid_link()


def claim_action(db: Session, token: str, purpose: Purpose) -> EmailAction:
    now = datetime.now(UTC)
    action = db.scalar(update(EmailAction).where(*_unclaimed_action(token, purpose, now))
                       .values(used_at=now).returning(EmailAction))
    if action is None:
        raise invalid_link()
    return action
