from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.security import create_access_token, hash_password
from app.domains.documents.model import Document
from app.domains.users.model import User
from app.main import app

from .test_user_service import create_fake_supabase_client


PASSWORD = "Test password with spaces "
ACCOUNT_EMAIL = "student@study-pilot-demo.org"


@pytest.fixture
def account(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(User(id=1, email=ACCOUNT_EMAIL, full_name="Test Student",
                    hashed_password=hash_password(PASSWORD), email_verified_at=datetime.now(UTC)))
        db.add(Document(id=1, owner_id=1, original_filename="test.pdf", stored_filename="test.pdf",
                        file_path="users/1/documents/test.pdf"))
        db.add(User(
            id=2,
            email="google-student@example.com",
            full_name="Google Student",
            hashed_password=None,
            google_subject="google-test-user-123",
        ))
        db.commit()

    def test_db():
        with Session(engine) as db:
            yield db

    removed = []
    monkeypatch.setitem(app.dependency_overrides, get_db, test_db)
    monkeypatch.setattr("app.domains.users.service.get_supabase_client", lambda: create_fake_supabase_client(removed))
    app.state.limiter.reset()
    with TestClient(app, headers={"Authorization": f"Bearer {create_access_token('1')}"}) as client:
        yield client, removed
    app.state.limiter.reset()
    engine.dispose()

def test_password_login_rejects_google_only_account(account):
    client, _ = account
    response = client.post("/auth/login", json={
        "email": "google-student@example.com",
        "password": "AnyTestPassword7!",
    })

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid email or password"}


@pytest.mark.parametrize("user_id", ["1", "2"])
def test_profile_can_rename_the_signed_in_user(account, user_id):
    client, _ = account
    headers = {"Authorization": f"Bearer {create_access_token(user_id)}"}
    other_id = "1" if user_id == "2" else "2"
    other_headers = {"Authorization": f"Bearer {create_access_token(other_id)}"}
    before = client.get("/users/me", headers=headers).json()
    other_before = client.get("/users/me", headers=other_headers).json()

    result = client.patch("/users/me", headers=headers, json={"full_name": "  Morgan Lee  "})

    assert result.status_code == 200
    renamed = result.json()
    assert renamed["full_name"] == "Morgan Lee"
    for key in ("id", "email", "has_password", "google_connected", "created_at", "role"):
        assert renamed[key] == before[key]
    assert client.get("/users/me", headers=headers).json() == renamed
    assert client.get("/users/me", headers=other_headers).json() == other_before


@pytest.mark.parametrize("body", [
    {},
    {"full_name": "   "},
    {"full_name": "A" * 151},
    {"full_name": "A\x00B"},
    {"full_name": "Valid Name", "email": "other@study-pilot-demo.org"},
])
def test_profile_rejects_invalid_or_uneditable_fields(account, body):
    client, _ = account

    assert client.patch("/users/me", json=body).status_code == 422
    assert client.get("/users/me").json()["full_name"] == "Test Student"


def test_profile_update_requires_authentication(account):
    client, _ = account

    assert client.patch("/users/me", headers={"Authorization": "Bearer invalid"},
                        json={"full_name": "Another Name"}).status_code == 401

def test_account_deletion_requires_current_password_and_preserves_data_on_failure(account):
    client, removed = account
    assert client.delete("/users/me").status_code == 405
    assert client.post("/users/me/delete", json={}).status_code == 422

    for password in [PASSWORD.strip(), "wrong-password", "a" * 73]:
        response = client.post("/users/me/delete", json={"password": password})
        assert response.status_code == 403
        assert response.json() == {"detail": {"code": "incorrect_password", "message": "That password is incorrect."}}
        assert password not in response.text
        assert not removed

    assert client.get("/users/me").status_code == 200
    assert client.get("/documents/1").status_code == 200


def test_correct_current_password_deletes_account_and_invalidates_session(account):
    client, removed = account
    response = client.post("/users/me/delete", json={"password": PASSWORD})
    assert response.status_code == 200
    assert removed == ["users/1/documents/test.pdf"]
    assert client.get("/users/me").status_code == 401


def test_current_password_does_not_replace_authentication(account):
    client, removed = account
    response = client.post("/users/me/delete", headers={"Authorization": "Bearer invalid"}, json={"password": PASSWORD})
    assert response.status_code == 401
    assert not removed


def test_account_password_confirmation_is_rate_limited(account):
    client, removed = account
    for _ in range(5):
        assert client.post("/users/me/delete", json={"password": "wrong-password"}).status_code == 403
    assert client.post("/users/me/delete", json={"password": PASSWORD}).status_code == 429
    assert client.get("/users/me").status_code == 200
    assert not removed

# Test that the password policy is enforced during user registration
@pytest.mark.parametrize(("password", "expected_status"), [
    ("study2026!", 422),       # No uppercase
    ("Ab3!xyz", 422),          # Only 7 characters
    ("STUDY2026!", 422),       # No lowercase
    ("StudyNotes!", 422),      # No digit
    ("Study2026 ", 422),       # A space is not a symbol
    ("OrbitQuiz7!Moon", 201),  # Meets all five rules
    ("Ab3!xyzQ" + "\u00e9" * 32, 201),  # 8 + 64 = 72 bytes
    ("Ab3!xyz" + "\u00e9" * 33, 422),   # 7 + 66 = 73 bytes
])
def test_signup_enforces_password_rules(account, monkeypatch, password, expected_status):
    client, _ = account

    response = client.post("/users/register", json={
        "verification_token": request_signup_token(client, monkeypatch),
        "full_name": "Test Student",
        "password": password,
    })

    assert response.status_code == expected_status

def request_signup_token(client, monkeypatch):
    messages = []
    monkeypatch.setattr("app.domains.auth.email_delivery.can_send", lambda: True)
    monkeypatch.setattr("app.domains.auth.email_delivery.send_action",
                        lambda _email, _purpose, token: messages.append(token))
    assert client.post("/auth/register/start", json={
        "email": "password-test@study-pilot-demo.org",
    }).status_code == 202
    return messages[0]


def test_signup_rejects_common_password(account, monkeypatch):
    client, _ = account

    response = client.post("/users/register", json={
        "verification_token": request_signup_token(client, monkeypatch),
        "full_name": "Test Student",
        "password": "Password123!",
    })

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "common_password"

def test_common_password_check_ignores_case():
    from app.domains.users.password_policy import is_common_password

    assert is_common_password("QwErTy")

def test_change_password_rejects_wrong_current_password(account):
    client, _ = account

    response = client.post("/users/me/password", json={
        "current_password": "wrong-password",
        "new_password": "OrbitQuiz7!Moon",
    })

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "incorrect_password"
    assert client.get("/users/me").status_code == 200

def test_change_password_rotates_sessions(account):
    client, _ = account
    email = ACCOUNT_EMAIL
    new_password = "OrbitQuiz7!Moon"

    other_login = client.post("/auth/login", json={
        "email": email,
        "password": PASSWORD,
    })
    assert other_login.status_code == 200
    other_headers = {
        "Authorization": f"Bearer {other_login.json()['access_token']}",
    }
    assert client.get("/users/me", headers=other_headers).status_code == 200

    changed = client.post("/users/me/password", json={
        "current_password": PASSWORD,
        "new_password": new_password,
    })
    assert changed.status_code == 200

    fresh_headers = {
        "Authorization": f"Bearer {changed.json()['access_token']}",
    }
    assert client.get("/users/me", headers=fresh_headers).status_code == 200
    assert client.get("/users/me").status_code == 401
    assert client.get("/users/me", headers=other_headers).status_code == 401

    assert client.post("/auth/login", json={
        "email": email, "password": PASSWORD,
    }).status_code == 401
    assert client.post("/auth/login", json={
        "email": email, "password": new_password,
    }).status_code == 200

def test_login_token_contains_session_version(account):
    from jose import jwt

    client, _ = account
    response = client.post("/auth/login", json={
        "email": ACCOUNT_EMAIL,
        "password": PASSWORD,
    })
    assert response.status_code == 200

    claims = jwt.get_unverified_claims(response.json()["access_token"])
    assert claims.get("session_version") == 0

def test_rejects_token_with_wrong_session_version(account):
    client, _ = account

    assert client.get("/users/me").status_code == 200

    token = create_access_token(subject="1", session_version=99)
    response = client.get(
        "/users/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401

def test_change_password_validation_does_not_echo_password(account):
    client, _ = account
    fake_password = "NeverEchoThis9!"

    response = client.post(
        "/users/me/password",
        json={"current_password": fake_password},
    )

    assert response.status_code == 422
    assert fake_password not in response.text

@pytest.mark.parametrize(
    ("new_password", "expected_code"),
    [
        ("orbitquiz7!moon", "weak_password"),
        ("Password123!", "common_password"),
    ],
)
def test_change_password_rejects_disallowed_new_password(
    account, new_password, expected_code
):
    client, _ = account
    response = client.post(
        "/users/me/password",
        json={"current_password": PASSWORD, "new_password": new_password},
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == expected_code
    assert client.get("/users/me").status_code == 200

@pytest.mark.parametrize(("path", "body"), [
    ("/users/me/password", {
        "current_password": "AnyTestPassword7!",
        "new_password": "AnotherTestPassword8!",
    }),
    ("/users/me/delete", {"password": "AnyTestPassword7!"}),
])
def test_google_only_account_cannot_use_password_actions(account, path, body):
    client, removed = account
    token = create_access_token("2")
    headers = {"Authorization": f"Bearer {token}"}

    response = client.post(path, json=body, headers=headers)

    assert response.status_code == 403
    assert removed == []
    assert client.get("/users/me", headers=headers).status_code == 200

@pytest.mark.parametrize(("user_id", "has_password", "google_connected"), [
    ("1", True, False),
    ("2", False, True),
])
def test_profile_reports_sign_in_methods(account, user_id, has_password, google_connected):
    client, _ = account
    token = create_access_token(user_id)
    response = client.get("/users/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    profile = response.json()
    assert profile["has_password"] is has_password
    assert profile["google_connected"] is google_connected
    assert "hashed_password" not in profile
    assert "google_subject" not in profile

@pytest.mark.parametrize(("enabled", "expected_status"), [(False, 503), (True, 200)])
def test_google_start_requires_configuration(account, monkeypatch, enabled, expected_status):
    from urllib.parse import urlsplit

    from pydantic import SecretStr

    from app.core.config import settings

    client, _ = account
    monkeypatch.setattr(settings, "google_oauth_client_id", "test-client")
    monkeypatch.setattr(settings, "google_oauth_client_secret", SecretStr("fake-secret") if enabled else None)
    monkeypatch.setattr(settings, "google_oauth_redirect_uri", "http://127.0.0.1:8000/auth/google/callback")
    monkeypatch.setattr(settings, "google_auth_frontend_origin", "http://localhost:5173")

    response = client.post("/auth/google/start", json={"browser_challenge": "A" * 43})

    assert response.status_code == expected_status
    if enabled:
        url = urlsplit(response.json()["authorization_url"])
        assert (url.scheme, url.netloc) == ("https", "accounts.google.com")
    else:
        assert response.json()["detail"]["code"] == "google_auth_unavailable"

def test_google_callback_redirects_when_state_is_unknown(account, monkeypatch):
    from pydantic import SecretStr

    from app.core.config import settings

    client, _ = account
    monkeypatch.setattr(settings, "google_oauth_client_id", "test-client")
    monkeypatch.setattr(settings, "google_oauth_client_secret", SecretStr("fake-secret"))
    monkeypatch.setattr(settings, "google_oauth_redirect_uri", "http://127.0.0.1:8000/auth/google/callback")
    monkeypatch.setattr(settings, "google_auth_frontend_origin", "http://localhost:5173")

    response = client.get(
        "/auth/google/callback",
        params={"state": "unknown-test-state", "code": "fake-provider-code"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == (
        "http://localhost:5173/auth/google/complete#error=google_state_invalid"
    )

def test_google_callback_redirects_with_only_handoff_code(account, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from pydantic import SecretStr

    from app.core.config import settings
    from app.domains.auth import router as auth_module
    from app.domains.auth.google_oauth import GoogleIdentity, make_pkce_challenge

    client, _ = account
    monkeypatch.setattr(settings, "google_oauth_client_id", "test-client")
    monkeypatch.setattr(settings, "google_oauth_client_secret", SecretStr("fake-secret"))
    monkeypatch.setattr(settings, "google_oauth_redirect_uri", "http://127.0.0.1:8000/auth/google/callback")
    monkeypatch.setattr(settings, "google_auth_frontend_origin", "http://localhost:5173")

    monkeypatch.setattr(auth_module, "exchange_google_code", lambda *_args, **_kwargs: "fake-id-token", raising=False)
    monkeypatch.setattr(
        auth_module, "verify_google_identity",
        lambda *_args, **_kwargs: GoogleIdentity("google-123", "new@example.com", "New Student"),
        raising=False,
    )

    verifier = "v" * 43
    started = client.post("/auth/google/start", json={
        "browser_challenge": make_pkce_challenge(verifier),
    })
    assert started.status_code == 200
    state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]

    response = client.get(
        "/auth/google/callback",
        params={"state": state, "code": "fake-provider-code"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    destination = urlsplit(response.headers["location"])
    assert destination.path == "/auth/google/complete"
    assert not destination.query
    fragment = parse_qs(destination.fragment)
    assert set(fragment) == {"code"}
    assert fragment["code"][0] not in {"fake-provider-code", "fake-id-token"}
    body = {"code": fragment["code"][0], "browser_verifier": verifier}
    finished = client.post("/auth/google/finish", json=body)
    assert finished.status_code == 200

    token = finished.json()["access_token"]
    profile = client.get("/users/me", headers={"Authorization": f"Bearer {token}"})
    assert profile.status_code == 200
    assert profile.json()["email"] == "new@example.com"
    assert profile.json()["has_password"] is False
    assert profile.json()["google_connected"] is True

    assert client.post("/auth/google/finish", json=body).status_code == 400

@pytest.mark.parametrize(("body", "submitted_value"), [
    ({"code": "A" * 43}, "A" * 43),
    ({"browser_verifier": "v" * 43}, "v" * 43),
])
def test_google_finish_validation_does_not_echo_secrets(account, body, submitted_value):
    client, _ = account

    response = client.post("/auth/google/finish", json=body)

    assert response.status_code == 422
    assert submitted_value not in response.text

@pytest.mark.parametrize(("password", "expected_status"), [
    ("wrong-password", 403),
    (PASSWORD, 200),
])
def test_google_link_start_requires_current_password(account, monkeypatch, password, expected_status):
    from pydantic import SecretStr

    from app.core.config import settings

    client, _ = account
    monkeypatch.setattr(settings, "google_oauth_client_id", "test-client")
    monkeypatch.setattr(settings, "google_oauth_client_secret", SecretStr("fake-secret"))
    monkeypatch.setattr(settings, "google_oauth_redirect_uri", "http://127.0.0.1:8000/auth/google/callback")
    monkeypatch.setattr(settings, "google_auth_frontend_origin", "http://localhost:5173")

    response = client.post("/users/me/google/start", json={
        "intent": "link",
        "current_password": password,
        "browser_challenge": "A" * 43,
    })

    assert response.status_code == expected_status
    if expected_status == 200:
        assert response.json()["authorization_url"].startswith("https://accounts.google.com/")
    else:
        assert response.json()["detail"]["code"] == "incorrect_password"

@pytest.mark.parametrize("session_rotated", [False, True])
def test_google_link_finish_connects_existing_account(account, monkeypatch, session_rotated):
    from urllib.parse import parse_qs, urlsplit

    from pydantic import SecretStr

    from app.core.config import settings
    from app.domains.auth import router as auth_module
    from app.domains.auth.google_oauth import GoogleIdentity, make_pkce_challenge
    from app.domains.users import router as account_module

    client, _ = account
    monkeypatch.setattr(settings, "google_oauth_client_id", "test-client")
    monkeypatch.setattr(settings, "google_oauth_client_secret", SecretStr("fake-secret"))
    monkeypatch.setattr(settings, "google_oauth_redirect_uri", "http://127.0.0.1:8000/auth/google/callback")
    monkeypatch.setattr(settings, "google_auth_frontend_origin", "http://localhost:5173")
    monkeypatch.setattr(auth_module, "exchange_google_code", lambda *_args, **_kw: "fake-id-token")
    monkeypatch.setattr(
        auth_module, "verify_google_identity",
        lambda *_args, **_kw: GoogleIdentity("linked-google-123", ACCOUNT_EMAIL, "Google Student"),
    )

    verifier = "v" * 43
    started = client.post("/users/me/google/start", json={
        "intent": "link",
        "current_password": PASSWORD,
        "browser_challenge": make_pkce_challenge(verifier),
    })
    assert started.status_code == 200
    state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]
    callback = client.get("/auth/google/callback", params={"state": state, "code": "fake-code"}, follow_redirects=False)
    assert callback.status_code == 303
    code = parse_qs(urlsplit(callback.headers["location"]).fragment)["code"][0]

    if session_rotated:
        redeem = account_module.redeem_google_account_handoff

        def redeem_and_rotate(db, *args, user, **kwargs):
            identity = redeem(db, *args, user=user, **kwargs)
            user.session_version = 2
            db.commit()
            return identity

        monkeypatch.setattr(account_module, "redeem_google_account_handoff", redeem_and_rotate)

    finished = client.post("/users/me/google/finish", json={
        "intent": "link", "code": code, "browser_verifier": verifier,
    })
    if session_rotated:
        assert finished.status_code == 409
        refreshed = {"Authorization": f"Bearer {create_access_token('1', session_version=2)}"}
        assert client.get("/users/me", headers=refreshed).json()["google_connected"] is False
        return

    assert finished.status_code == 200
    assert finished.json() == {"action": "linked"}

    profile = client.get("/users/me")
    assert profile.status_code == 200
    assert profile.json()["id"] == 1
    assert profile.json()["has_password"] is True
    assert profile.json()["google_connected"] is True

@pytest.mark.parametrize(("subject", "expected_status"), [
    ("different-google-account", 403),
    ("google-test-user-123", 200),
])
def test_google_only_account_deletion_requires_matching_subject(account, monkeypatch, subject, expected_status):
    from urllib.parse import parse_qs, urlsplit
    from pydantic import SecretStr
    from app.core.config import settings
    from app.domains.auth import router as auth_module
    from app.domains.auth.google_oauth import GoogleIdentity, make_pkce_challenge

    client, _ = account
    monkeypatch.setattr(settings, "google_oauth_client_id", "test-client")
    monkeypatch.setattr(settings, "google_oauth_client_secret", SecretStr("fake-secret"))
    monkeypatch.setattr(settings, "google_oauth_redirect_uri", "http://127.0.0.1:8000/auth/google/callback")
    monkeypatch.setattr(settings, "google_auth_frontend_origin", "http://localhost:5173")
    monkeypatch.setattr(auth_module, "exchange_google_code", lambda *_args, **_kw: "fake-id-token")
    monkeypatch.setattr(
        auth_module, "verify_google_identity",
        lambda *_args, **_kw: GoogleIdentity(subject, "google-student@example.com", "Google Student"),
    )

    headers = {"Authorization": f"Bearer {create_access_token('2')}"}
    verifier = "v" * 43
    started = client.post("/users/me/google/start", headers=headers, json={
        "intent": "delete", "browser_challenge": make_pkce_challenge(verifier),
    })
    assert started.status_code == 200

    state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]
    callback = client.get("/auth/google/callback", params={"state": state, "code": "fake-code"}, follow_redirects=False)
    assert callback.status_code == 303
    code = parse_qs(urlsplit(callback.headers["location"]).fragment)["code"][0]

    finished = client.post("/users/me/google/finish", headers=headers, json={
        "intent": "delete", "code": code, "browser_verifier": verifier,
    })
    assert finished.status_code == expected_status
    if expected_status == 200:
        assert finished.json() == {"action": "deleted"}

    assert client.get("/users/me", headers=headers).status_code == (401 if expected_status == 200 else 200)
    assert client.get("/users/me").status_code == 200
