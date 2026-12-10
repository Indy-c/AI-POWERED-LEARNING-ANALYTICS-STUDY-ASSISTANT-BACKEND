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


@pytest.fixture
def account(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(User(id=1, email="student@example.com", full_name="Test Student", hashed_password=hash_password(PASSWORD)))
        db.add(Document(id=1, owner_id=1, original_filename="test.pdf", stored_filename="test.pdf",
                        file_path="users/1/documents/test.pdf"))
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
def test_signup_enforces_password_rules(account, password, expected_status):
    client, _ = account

    response = client.post("/users/register", json={
        "email": "password-test@example.com",
        "full_name": "Test Student",
        "password": password,
    })

    assert response.status_code == expected_status

def test_signup_rejects_common_password(account):
    client, _ = account

    response = client.post("/users/register", json={
        "email": "common-test@example.com",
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
    email = "student@example.com"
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
        "email": "student@example.com",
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
