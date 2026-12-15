from base64 import urlsafe_b64encode
from hashlib import sha256
from urllib.parse import urlencode
from httpx import Client, HTTPError

from dataclasses import dataclass
from functools import partial
from hmac import compare_digest

from email_validator import EmailNotValidError, validate_email
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token as google_id_token

# Generate a PKCE challenge from a verifier string
def make_pkce_challenge(verifier: str) -> str:
    digest = sha256(verifier.encode("ascii")).digest()
    return urlsafe_b64encode(digest).decode("ascii").rstrip("=")

# Build the Google OAuth 2.0 authorization URL with the required parameters
def build_google_authorization_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    nonce: str,
    code_challenge: str,
    select_account: bool = False,
) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if select_account:
        params["prompt"] = "select_account"
    return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"

class GoogleOAuthError(Exception):
    pass

# Exchange the authorization code received from Google for an ID token
def exchange_google_code(
    client: Client, *, code: str, client_id: str, client_secret: str,
    redirect_uri: str, verifier: str,
) -> str:
    try:
        response = client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
            timeout=10.0,
            follow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json()
    except (HTTPError, ValueError):
        raise GoogleOAuthError("Google could not complete sign-in.") from None

    token = payload.get("id_token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not token:
        raise GoogleOAuthError("Google did not return an ID token.")
    return token

@dataclass(frozen=True)
class GoogleIdentity:
    subject: str
    email: str
    full_name: str


def verify_google_identity(
    token: str, *, client_id: str, expected_nonce_hash: str
) -> GoogleIdentity:
    try:
        claims = google_id_token.verify_oauth2_token(
            token, partial(GoogleRequest(), timeout=10.0), audience=client_id,
        )
    except (GoogleAuthError, ValueError):
        raise GoogleOAuthError("Google identity could not be verified.") from None

    nonce = claims.get("nonce")
    if not isinstance(nonce, str) or not compare_digest(
        sha256(nonce.encode("utf-8")).hexdigest(), expected_nonce_hash
    ):
        raise GoogleOAuthError("Google sign-in did not match this request.")

    subject = claims.get("sub")
    email = claims.get("email")
    if not isinstance(subject, str) or not 1 <= len(subject) <= 255:
        raise GoogleOAuthError("Google did not provide an account ID.")
    if not isinstance(email, str) or claims.get("email_verified") is not True:
        raise GoogleOAuthError("Google did not provide a verified email address.")

    try:
        email = validate_email(email, check_deliverability=False).normalized
    except EmailNotValidError:
        raise GoogleOAuthError("Google did not provide a valid email address.") from None

    name = claims.get("name")
    full_name = name.strip()[:150] if isinstance(name, str) else ""
    return GoogleIdentity(subject, email, full_name or "Student")
