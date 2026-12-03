from fastapi import APIRouter, Request, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.rate_limit import limiter
from app.core.security import verify_password
from app.domains.users.schemas import AccountDeletionRequest, UserCreate, UserRead
from app.domains.users.service import get_user_by_email, create_user, delete_current_user_account
from app.domains.auth.dependencies import get_current_user
from app.domains.users.model import User

# Routes for user account management
router = APIRouter(prefix="/users", tags=["Users"])

# Register a new user account
@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
@limiter.limit("5/minute")  # Example: limit to 5 registration attempts per minute per IP
def register_user(request: Request, user_data: UserCreate, db: Session = Depends(get_db)):
    # Check if the email is already registered
    existing_user = get_user_by_email(db, user_data.email)
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email is already registered",
        )
    return create_user(db, user_data)

# Get the current user's profile
@router.get("/me", response_model=UserRead)
def read_current_user(current_user: User = Depends(get_current_user)):
    return current_user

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
