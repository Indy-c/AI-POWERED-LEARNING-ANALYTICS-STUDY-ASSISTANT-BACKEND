from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.domains.users.model import User

# Reads Bearer tokens from the Authorization header
bearer_scheme = HTTPBearer()

# Get the currently logged-in user from the JWT token
def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    credential_exception = HTTPException(
        status_code = status.HTTP_401_UNAUTHORIZED, 
        detail = "Could not validate credentials",
    )
    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
        user_id: str = payload.get("sub")
    except JWTError as exc: 
        raise credential_exception from exc
    if not isinstance(user_id, str) or not user_id.isascii() or not user_id.isdigit() or len(user_id) > 18:
        raise credential_exception
    # Check if the session version in the token matches the user's current session version
    token_version = payload.get("session_version", 0)

    if type(token_version) is not int or token_version < 0:
        raise credential_exception

    user = db.get(User, int(user_id))
    if user is None or not user.is_active or user.session_version != token_version:
        raise credential_exception

    return user


def require_student(user: User = Depends(get_current_user)) -> User:
    if user.role != "student" or not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Student access required.")
    return user
