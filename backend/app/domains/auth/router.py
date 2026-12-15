import secrets

from fastapi import APIRouter, BackgroundTasks, Request, Depends, HTTPException, Response, status
from sqlalchemy import update
from sqlalchemy.orm import Session

from urllib.parse import urlencode

from fastapi.responses import RedirectResponse
from httpx import Client

from app.core.database import get_db
from app.core.security import create_access_token, hash_password, verify_password
from app.core.rate_limit import limiter
from app.core.config import settings
from app.domains.auth.schemas import GoogleAuthConfig, GoogleAuthStartRequest, GoogleAuthStartResponse, LoginRequest, TokenResponse, GoogleAuthFinishRequest
from app.domains.users.service import get_user_by_email
from app.domains.users.model import User
from app.domains.users.password_policy import require_new_password
from app.domains.auth import email_delivery
from app.domains.auth.email_actions import (
    EmailActionStart, EmailLinkCheck, PasswordResetFinish, check_action, claim_action,
    invalid_link, is_supported_inbox, issue_action,
)
from app.domains.auth.google_service import start_google_sign_in, claim_google_callback, save_google_handoff, get_or_create_google_user, redeem_google_sign_in_handoff, GoogleAccountConflict
from app.domains.auth.google_oauth import GoogleOAuthError, exchange_google_code, verify_google_identity

# Routes for authentication
router = APIRouter(prefix="/auth", tags=["Auth"])

# Log in and receive an access token
@router.post("/login", response_model=TokenResponse)
@limiter.limit("5/minute")  # Example: limit to 5 login attempts per minute per IP
def login(request: Request, login_data: LoginRequest, db: Session = Depends(get_db)):
    # Find the user by email
    user = get_user_by_email(db, login_data.email)
    if (user is None or not user.is_active or user.email_verified_at is None
            or user.hashed_password is None or not is_supported_inbox(user.email)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    # Verify the password
    if len(login_data.password.encode("utf-8")) > 72 or not verify_password(login_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    # Create and return an access token
    access_token = create_access_token(
        subject=str(user.id),
        session_version=user.session_version,
    )
    return TokenResponse(access_token=access_token)


@router.get("/password-email/config")
def get_password_email_config():
    return {"enabled": email_delivery.can_send()}


@router.post("/email-link/check", status_code=204, response_class=Response)
@limiter.limit("30/minute")
def check_email_link(request: Request, submission: EmailLinkCheck, db: Session = Depends(get_db)):
    check_action(db, submission.token.get_secret_value(), submission.purpose)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


def _require_email_delivery() -> None:
    if not email_delivery.can_send():
        raise HTTPException(503, "Account email is temporarily unavailable. Try again later.")


@router.post("/register/start", status_code=202)
@limiter.limit("10/hour")
def start_registration(request: Request, submission: EmailActionStart, tasks: BackgroundTasks,
                       db: Session = Depends(get_db)):
    if not is_supported_inbox(submission.email):
        raise HTTPException(422, detail={"code": "unsupported_email",
                                         "message": "Enter an email address where you can receive mail."})
    _require_email_delivery()
    resend_key = secrets.token_urlsafe(32)
    previous = submission.resend_key.get_secret_value() if submission.resend_key else None
    if get_user_by_email(db, submission.email) is None:
        token = issue_action(db, submission.email, "register", resend_key=resend_key, previous_key=previous)
        if token:
            tasks.add_task(email_delivery.send_action, submission.email, "register", token)
    return {"message": "If this address can be registered, we'll email you a link.", "resend_key": resend_key}


@router.post("/password/reset/start", status_code=202)
@limiter.limit("10/hour")
def start_password_reset(request: Request, submission: EmailActionStart, tasks: BackgroundTasks,
                         db: Session = Depends(get_db)):
    _require_email_delivery()
    resend_key = secrets.token_urlsafe(32)
    previous = submission.resend_key.get_secret_value() if submission.resend_key else None
    user = get_user_by_email(db, submission.email)
    if (user is not None and user.is_active and user.hashed_password is not None
            and user.email_verified_at is not None and is_supported_inbox(user.email)):
        token = issue_action(db, user.email, "reset", user, resend_key=resend_key, previous_key=previous)
        if token:
            tasks.add_task(email_delivery.send_action, user.email, "reset", token)
    return {"message": "If this address has an account with a password, we'll email you a reset link.",
            "resend_key": resend_key}


@router.post("/password/reset/finish", status_code=204, response_class=Response)
@limiter.limit("10/hour")
def finish_password_reset(request: Request, submission: PasswordResetFinish, db: Session = Depends(get_db)):
    password = submission.new_password.get_secret_value()
    require_new_password(password)
    action = claim_action(db, submission.token.get_secret_value(), "reset")
    changed = db.execute(update(User).where(
        User.id == action.user_id, User.session_version == action.session_version,
        User.is_active.is_(True), User.email_verified_at.is_not(None), User.hashed_password.is_not(None),
    ).values(hashed_password=hash_password(password), session_version=User.session_version + 1))
    if changed.rowcount != 1:
        raise invalid_link()
    db.commit()
    return Response(status_code=204)

# Get the Google authentication configuration
@router.get("/google/config", response_model=GoogleAuthConfig)
def get_google_auth_config() -> GoogleAuthConfig:
    return GoogleAuthConfig(enabled=settings.google_auth_enabled)

# Start the Google OAuth sign-in process
@router.post("/google/start", response_model=GoogleAuthStartResponse)
@limiter.limit("10/minute")
def start_google_auth(
    request: Request,
    data: GoogleAuthStartRequest,
    db: Session = Depends(get_db),
) -> GoogleAuthStartResponse:
    client_id = settings.google_oauth_client_id
    redirect_uri = settings.google_oauth_redirect_uri
    if not settings.google_auth_enabled or not client_id or not redirect_uri:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "google_auth_unavailable",
                "message": "Google sign-in is not available right now.",
            },
        )

    authorization_url = start_google_sign_in(
        db, client_id=client_id, redirect_uri=redirect_uri,
        browser_challenge=data.browser_challenge,
    )
    return GoogleAuthStartResponse(authorization_url=authorization_url)

def _google_callback_redirect(frontend_origin: str, **fragment: str) -> RedirectResponse:
    url = f"{frontend_origin.rstrip('/')}/auth/google/complete#{urlencode(fragment)}"
    return RedirectResponse(
        url=url,
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.get("/google/callback")
@limiter.limit("10/minute")
def google_auth_callback(
    request: Request,
    state: str | None = None,
    code: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
) -> RedirectResponse:
    frontend_origin = settings.google_auth_frontend_origin
    client_id = settings.google_oauth_client_id
    secret = settings.google_oauth_client_secret
    redirect_uri = settings.google_oauth_redirect_uri
    if not settings.google_auth_enabled or not (frontend_origin and client_id and secret and redirect_uri):
        raise HTTPException(status_code=503, detail="Google sign-in is not available right now.")

    claim = claim_google_callback(db, state) if state else None
    if claim is None:
        return _google_callback_redirect(frontend_origin, error="google_state_invalid")
    if error == "access_denied":
        return _google_callback_redirect(frontend_origin, error="google_canceled")
    if error or not code:
        return _google_callback_redirect(frontend_origin, error="google_sign_in_unavailable")

    try:
        with Client() as client:
            token = exchange_google_code(
                client, code=code, client_id=client_id, client_secret=secret.get_secret_value(),
                redirect_uri=redirect_uri, verifier=claim.google_code_verifier,
            )
        identity = verify_google_identity(
            token, client_id=client_id, expected_nonce_hash=claim.nonce_hash,
        )
    except GoogleOAuthError:
        return _google_callback_redirect(frontend_origin, error="google_sign_in_unavailable")

    handoff = save_google_handoff(db, state_hash=claim.state_hash, identity=identity)
    if handoff is None:
        return _google_callback_redirect(frontend_origin, error="google_state_invalid")

    return _google_callback_redirect(frontend_origin, code=handoff)

@router.post("/google/finish", response_model=TokenResponse)
@limiter.limit("10/minute")
def finish_google_auth(
    request: Request,
    data: GoogleAuthFinishRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    if not settings.google_auth_enabled:
        raise HTTPException(status_code=503, detail="Google sign-in is not available right now.")

    identity = redeem_google_sign_in_handoff(db, data.code, data.browser_verifier)
    if identity is None:
        raise HTTPException(status_code=400, detail="This Google sign-in is no longer valid. Start again.")

    try:
        user = get_or_create_google_user(db, identity)
    except GoogleAccountConflict:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "google_account_conflict",
                "message": "Sign in to your existing StudyPilot account, then connect Google in Account.",
            },
        ) from None

    if not user.is_active:
        raise HTTPException(status_code=403, detail="This account is not active.")

    return TokenResponse(access_token=create_access_token(
        subject=str(user.id),
        session_version=user.session_version,
    ))
