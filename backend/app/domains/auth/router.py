from fastapi import APIRouter, Request, Depends, HTTPException, status
from sqlalchemy.orm import Session

from urllib.parse import urlencode

from fastapi.responses import RedirectResponse
from httpx import Client

from app.core.database import get_db
from app.core.security import create_access_token, verify_password
from app.core.rate_limit import limiter
from app.core.config import settings
from app.domains.auth.schemas import GoogleAuthConfig, GoogleAuthStartRequest, GoogleAuthStartResponse, LoginRequest, TokenResponse, GoogleAuthFinishRequest
from app.domains.users.service import get_user_by_email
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
    if user is None or user.hashed_password is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    # Verify the password
    if not verify_password(login_data.password, user.hashed_password):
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
