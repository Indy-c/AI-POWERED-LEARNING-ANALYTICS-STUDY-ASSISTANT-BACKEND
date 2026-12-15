from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr, StringConstraints

# Data needed to create a new user
class UserCreate(BaseModel):
    email: EmailStr
    full_name: str
    password: str


class AccountDeletionRequest(BaseModel):
    password: SecretStr


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=150, pattern=r"^[^\x00-\x1f\x7f]+$",
    )]

# Data returned when fetching user details
class UserRead(BaseModel):
    id: int
    email: EmailStr
    full_name: str
    is_active: bool
    role: str
    has_password: bool
    google_connected: bool
    created_at: datetime
    updated_at: datetime
    
    model_config = {"from_attributes": True}

# Data needed to change a user's password
class PasswordChangeRequest(BaseModel):
    current_password: SecretStr
    new_password: SecretStr

