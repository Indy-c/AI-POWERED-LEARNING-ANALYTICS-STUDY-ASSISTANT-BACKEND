from string import punctuation
from functools import cache
import gzip
from pathlib import Path

from fastapi import HTTPException

# Password policy validation function
def password_policy_error(password: str) -> str | None:
    if len(password) < 8:
        return "Use at least 8 characters."
    if not any("A" <= char <= "Z" for char in password):
        return "Use at least one uppercase letter (A-Z)."
    if not any("a" <= char <= "z" for char in password):
        return "Use at least one lowercase letter (a-z)."
    if not any("0" <= char <= "9" for char in password):
        return "Use at least one digit (0-9)."
    if not any(char in punctuation for char in password):
        return "Use at least one symbol"
    if len(password.encode("utf-8")) > 72:
        return "This password is too long. Shorten it and try again."
    return None


# Check if the password is a common password
@cache
def load_common_passwords() -> frozenset[str]:
    path = Path(__file__).with_name("common-passwords.txt.gz")
    with gzip.open(path, "rt", encoding="utf-8") as source:
        passwords = {line.casefold() for line in source.read().splitlines()}

    passwords.add("password123!")  # Add a known common password to the set
    return frozenset(passwords)

def is_common_password(password: str) -> bool:
    return password.casefold() in load_common_passwords()


def require_new_password(password: str) -> None:
    error = password_policy_error(password)
    if error:
        raise HTTPException(422, detail={"code": "weak_password", "message": error})
    if is_common_password(password):
        raise HTTPException(422, detail={"code": "common_password",
                                         "message": "That password is too common. Choose a different one."})
