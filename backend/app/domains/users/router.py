from datetime import UTC, datetime

from fastapi import APIRouter, Request, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import limiter
from app.core.security import create_access_token, verify_password
from app.domains.users.schemas import AccountDeletionRequest, PasswordChangeRequest, ProfileUpdate, UserCreate, UserRead
from app.domains.users.service import (
    create_user,
    delete_current_user_account,
    get_user_by_email,
    update_profile_name,
    update_user_password,
)
from app.domains.users.model import User
from app.domains.users.password_policy import require_new_password
from app.domains.auth.email_actions import RegistrationFinish, claim_action, invalid_link
from app.domains.auth.schemas import (
    GoogleAccountStartRequest,
    GoogleAuthStartResponse,
    TokenResponse,
    GoogleAccountFinishRequest,
    GoogleAccountFinishResponse,
)
from app.domains.auth.dependencies import get_current_user
from app.domains.auth.google_service import start_google_account_action, GoogleAccountConflict, link_google_account, redeem_google_account_handoff

# Routes for user account management
router = APIRouter(prefix="/users", tags=["Users"])

# Register a new user account
@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
@limiter.limit("5/minute")  # Example: limit to 5 registration attempts per minute per IP
def register_user(request: Request, registration: RegistrationFinish, db: Session = Depends(get_db)):
    password = registration.password.get_secret_value()
    require_new_password(password)
    action = claim_action(db, registration.verification_token.get_secret_value(), "register")
    if get_user_by_email(db, action.delivery_email) is not None:
        raise invalid_link()
    try:
        return create_user(
            db, UserCreate(email=action.delivery_email, full_name=registration.full_name, password=password),
            verified_at=datetime.now(UTC),
        )
    except IntegrityError:
        db.rollback()
        raise invalid_link() from None

# Get the current user's profile
@router.get("/me", response_model=UserRead)
def read_current_user(current_user: User = Depends(get_current_user)):
    return current_user


@router.patch("/me", response_model=UserRead)
def update_current_user(
    profile: ProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return update_profile_name(db, current_user, profile.full_name)

# Delete the current user's account and all owned data
@router.post("/me/delete")
@limiter.limit("5/minute")
def delete_my_account(
    request: Request,
    confirmation: AccountDeletionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    password = confirmation.password.get_secret_value()
    try:
        # bcrypt accepts passwords of at most 72 UTF-8 bytes.
        verified = 0 < len(password.encode("utf-8")) <= 72 and verify_password(
            password, current_user.hashed_password,
        )
    except ValueError:
        verified = False
    if not verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "incorrect_password", "message": "That password is incorrect."},
        )
    delete_current_user_account(db, current_user)
    
    return {"detail": "User account deleted successfully"}

@router.post("/me/password", response_model=TokenResponse)
@limiter.limit("5/minute")
def change_password(
    request: Request,
    change: PasswordChangeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    password = change.current_password.get_secret_value()

    try:
        verified = 0 < len(password.encode("utf-8")) <= 72 and verify_password(
            password, current_user.hashed_password
        )
    except ValueError:
        verified = False

    if not verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "incorrect_password",
                "message": "That password is incorrect.",
            },
        )

    new_password = change.new_password.get_secret_value()
    require_new_password(new_password)
    if new_password == password:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "password_unchanged",
                "message": "Choose a password different from your current one.",
            },
        )

    user_id = current_user.id
    new_version = update_user_password(
        db, user_id, current_user.session_version, new_password
    )
    if new_version is None:
        raise HTTPException(
            status_code=409,
            detail="Your account was updated in another session. Sign in again.",
        )

    return TokenResponse(
        access_token=create_access_token(str(user_id), session_version=new_version)
    )

@router.post("/me/google/start", response_model=GoogleAuthStartResponse)
@limiter.limit("5/minute")
def start_google_account(
    request: Request,
    data: GoogleAccountStartRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> GoogleAuthStartResponse:
    client_id = settings.google_oauth_client_id
    redirect_uri = settings.google_oauth_redirect_uri
    if not settings.google_auth_enabled or not client_id or not redirect_uri:
        raise HTTPException(status_code=503, detail="Google sign-in is not available right now.")

    if data.intent == "delete":
        if current_user.has_password or not current_user.google_connected:
            raise HTTPException(status_code=403, detail="Use your password to confirm account deletion.")
    else:
        password = data.current_password.get_secret_value() if data.current_password is not None else ""
        try:
            verified = 0 < len(password.encode("utf-8")) <= 72 and verify_password(
                password, current_user.hashed_password,
            )
        except ValueError:
            verified = False

        if not verified:
            raise HTTPException(
                status_code=403,
                detail={"code": "incorrect_password", "message": "That password is incorrect."},
            )
        if current_user.google_connected:
            raise HTTPException(status_code=409, detail="Google is already connected.")

    url = start_google_account_action(
        db, user=current_user, intent=data.intent, client_id=client_id,
        redirect_uri=redirect_uri, browser_challenge=data.browser_challenge,
    )
    return GoogleAuthStartResponse(authorization_url=url)

@router.post("/me/google/finish", response_model=GoogleAccountFinishResponse)
@limiter.limit("5/minute")
def finish_google_account(
    request: Request,
    data: GoogleAccountFinishRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> GoogleAccountFinishResponse:
    if not settings.google_auth_enabled:
        raise HTTPException(status_code=503, detail="Google sign-in is not available right now.")

    # Redeeming the handoff commits and expires the user loaded for this request.
    user_id, expected_version = current_user.id, current_user.session_version
    identity = redeem_google_account_handoff(
        db, data.code, data.browser_verifier, user=current_user, intent=data.intent,
    )
    if identity is None:
        raise HTTPException(status_code=400, detail="This Google confirmation is no longer valid. Start again.")

    if data.intent == "delete":
        if current_user.has_password or current_user.google_subject != identity.subject:
            raise HTTPException(status_code=403, detail="Confirm with the Google account connected to StudyPilot.")

        delete_current_user_account(db, current_user)
        return GoogleAccountFinishResponse(action="deleted")
    try:
        link_google_account(db, user_id=user_id, expected_version=expected_version, identity=identity)
    except GoogleAccountConflict:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "google_link_conflict",
                "message": "Could not connect Google. Choose an account with the same email address.",
            },
        ) from None

    return GoogleAccountFinishResponse(action="linked")
