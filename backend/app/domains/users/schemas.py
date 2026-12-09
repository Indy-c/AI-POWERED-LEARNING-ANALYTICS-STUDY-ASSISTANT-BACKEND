from pydantic import BaseModel, EmailStr, SecretStr
from datetime import datetime

# Data needed to create a new user
class UserCreate(BaseModel):
    email: EmailStr
    full_name: str
    password: str


class AccountDeletionRequest(BaseModel):
    password: SecretStr

# Data returned when fetching user details
class UserRead(BaseModel):
    id: int
    email: EmailStr
    full_name: str
    is_active: bool
    role: str
    created_at: datetime
    updated_at: datetime
    
    model_config = {"from_attributes": True}

# Data needed to change a user's password
class PasswordChangeRequest(BaseModel):
    current_password: SecretStr
    new_password: SecretStr

