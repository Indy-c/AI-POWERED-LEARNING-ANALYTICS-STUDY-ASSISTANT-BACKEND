from pydantic import BaseModel, EmailStr, Field, SecretStr
from typing import Literal
# Data needed to log in
class LoginRequest(BaseModel):
    email: EmailStr
    password: str

# Token returned after successful login
class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"

# Data needed to change a user's password
class GoogleAuthConfig(BaseModel):
    enabled: bool


class GoogleAuthStartRequest(BaseModel):
    browser_challenge: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")

class GoogleAuthStartResponse(BaseModel):
    authorization_url: str

class GoogleAuthFinishRequest(BaseModel):
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    browser_verifier: str = Field(pattern=r"^[A-Za-z0-9._~-]{43,128}$")

class GoogleAccountStartRequest(GoogleAuthStartRequest):
    intent: Literal["link"]
    current_password: SecretStr

class GoogleAccountFinishRequest(GoogleAuthFinishRequest):
    intent: Literal["link"]

class GoogleAccountFinishResponse(BaseModel):
    action: Literal["linked"]

class GoogleAccountStartRequest(GoogleAuthStartRequest):
    intent: Literal["link", "delete"]
    current_password: SecretStr | None = None

class GoogleAccountFinishRequest(GoogleAuthFinishRequest):
    intent: Literal["link", "delete"]

class GoogleAccountFinishResponse(BaseModel):
    action: Literal["linked", "deleted"]