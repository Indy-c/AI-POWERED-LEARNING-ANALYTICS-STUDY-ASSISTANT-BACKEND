from datetime import datetime, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe

from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from sqlalchemy import delete, update, select, func

from app.domains.users.model import User
from app.domains.users.service import get_user_by_email
from app.domains.auth.google_oauth import build_google_authorization_url, make_pkce_challenge, GoogleIdentity
from app.domains.auth.model import GoogleOAuthFlow
from dataclasses import dataclass


def _hash_token(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _start_google_flow(
    db: Session, *, client_id: str, redirect_uri: str,
    browser_challenge: str, intent: str, user: User | None = None,
) -> str:
    state = token_urlsafe(32)
    nonce = token_urlsafe(32)
    verifier = token_urlsafe(32)
    now = datetime.now(timezone.utc)
    db.execute(
        delete(GoogleOAuthFlow).where(GoogleOAuthFlow.expires_at <= now)
    )

    db.add(GoogleOAuthFlow(
        state_hash=_hash_token(state),
        nonce_hash=_hash_token(nonce),
        google_code_verifier=verifier,
        browser_challenge=browser_challenge,
        intent=intent,
        user_id=user.id if user is not None else None,
        session_version=user.session_version if user is not None else None,
        expires_at=now + timedelta(minutes=10),
    ))
    db.commit()

    return build_google_authorization_url(
        client_id=client_id, redirect_uri=redirect_uri,
        state=state, nonce=nonce, code_challenge=make_pkce_challenge(verifier),
        select_account=user is not None,
    )


def start_google_sign_in(
    db: Session, *, client_id: str, redirect_uri: str, browser_challenge: str
) -> str:
    return _start_google_flow(
        db, client_id=client_id, redirect_uri=redirect_uri,
        browser_challenge=browser_challenge, intent="sign_in",
    )


def start_google_account_action(
    db: Session, *, user: User, intent: str, client_id: str,
    redirect_uri: str, browser_challenge: str,
) -> str:
    return _start_google_flow(
        db, client_id=client_id, redirect_uri=redirect_uri,
        browser_challenge=browser_challenge, intent=intent, user=user,
    )

@dataclass(frozen=True, repr=False)
class GoogleCallbackClaim:
    state_hash: str
    nonce_hash: str
    google_code_verifier: str


def claim_google_callback(db: Session, state: str) -> GoogleCallbackClaim | None:
    row = db.execute(
        update(GoogleOAuthFlow)
        .where(
            GoogleOAuthFlow.state_hash == _hash_token(state),
            GoogleOAuthFlow.status == "pending",
            GoogleOAuthFlow.expires_at > datetime.now(timezone.utc),
            GoogleOAuthFlow.google_code_verifier.is_not(None),
        )
        .values(status="processing")
        .returning(
            GoogleOAuthFlow.state_hash,
            GoogleOAuthFlow.nonce_hash,
            GoogleOAuthFlow.google_code_verifier,
        )
    ).one_or_none()

    if row is None:
        db.rollback()
        return None

    claim = GoogleCallbackClaim(*row)
    db.execute(
        update(GoogleOAuthFlow)
        .where(GoogleOAuthFlow.state_hash == claim.state_hash)
        .values(google_code_verifier=None)
    )
    db.commit()
    return claim

def save_google_handoff(
    db: Session, *, state_hash: str, identity: GoogleIdentity
) -> str | None:
    code = token_urlsafe(32)
    now = datetime.now(timezone.utc)

    saved_state = db.execute(
        update(GoogleOAuthFlow)
        .where(
            GoogleOAuthFlow.state_hash == state_hash,
            GoogleOAuthFlow.status == "processing",
            GoogleOAuthFlow.expires_at > now,
        )
        .values(
            status="ready",
            handoff_hash=_hash_token(code),
            verified_subject=identity.subject,
            verified_email=identity.email,
            verified_full_name=identity.full_name,
            expires_at=now + timedelta(seconds=60),
        )
        .returning(GoogleOAuthFlow.state_hash)
    ).scalar_one_or_none()

    if saved_state is None:
        db.rollback()
        return None

    db.commit()
    return code

def _redeem_google_handoff(
    db: Session, code: str, browser_verifier: str, *,
    intent: str, user: User | None = None,
) -> GoogleIdentity | None:
    user_id = user.id if user is not None else None
    session_version = user.session_version if user is not None else None

    row = db.execute(
        delete(GoogleOAuthFlow)
        .where(
            GoogleOAuthFlow.handoff_hash == _hash_token(code),
            GoogleOAuthFlow.browser_challenge == make_pkce_challenge(browser_verifier),
            GoogleOAuthFlow.intent == intent,
            GoogleOAuthFlow.user_id == user_id,
            GoogleOAuthFlow.session_version == session_version,
            GoogleOAuthFlow.status == "ready",
            GoogleOAuthFlow.expires_at > datetime.now(timezone.utc),
            GoogleOAuthFlow.verified_subject.is_not(None),
            GoogleOAuthFlow.verified_email.is_not(None),
            GoogleOAuthFlow.verified_full_name.is_not(None),
        )
        .returning(
            GoogleOAuthFlow.verified_subject,
            GoogleOAuthFlow.verified_email,
            GoogleOAuthFlow.verified_full_name,
        )
    ).one_or_none()

    if row is None:
        db.rollback()
        return None

    identity = GoogleIdentity(*row)
    db.commit()
    return identity

def redeem_google_sign_in_handoff(
    db: Session, code: str, browser_verifier: str,
) -> GoogleIdentity | None:
    return _redeem_google_handoff(db, code, browser_verifier, intent="sign_in")


def redeem_google_account_handoff(
    db: Session, code: str, browser_verifier: str, *, user: User, intent: str,
) -> GoogleIdentity | None:
    return _redeem_google_handoff(db, code, browser_verifier, intent=intent, user=user)

class GoogleAccountConflict(Exception):
    pass

def link_google_account(
    db: Session, *, user_id: int, expected_version: int, identity: GoogleIdentity,
) -> None:
    try:
        linked_id = db.execute(
            update(User)
            .where(
                User.id == user_id,
                User.session_version == expected_version,
                User.is_active.is_(True),
                User.hashed_password.is_not(None),
                User.google_subject.is_(None),
                func.lower(User.email) == func.lower(identity.email),
            )
            .values(google_subject=identity.subject)
            .returning(User.id)
        ).scalar_one_or_none()

        if linked_id is None:
            db.rollback()
            raise GoogleAccountConflict("Google could not be connected to this account.")

        db.commit()
    except IntegrityError:
        db.rollback()
        raise GoogleAccountConflict("This Google account is already connected.") from None

def get_or_create_google_user(db: Session, identity: GoogleIdentity) -> User:
    by_subject = select(User).where(User.google_subject == identity.subject)
    user = db.scalar(by_subject)
    if user is not None:
        return user

    if get_user_by_email(db, identity.email) is not None:
        raise GoogleAccountConflict("An account already uses this email.")

    user = User(
        email=identity.email,
        full_name=identity.full_name,
        hashed_password=None,
        google_subject=identity.subject,
    )
    db.add(user)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(by_subject)
        if existing is not None:
            return existing
        if get_user_by_email(db, identity.email) is not None:
            raise GoogleAccountConflict("An account already uses this email.") from None
        raise

    db.refresh(user)
    return user
