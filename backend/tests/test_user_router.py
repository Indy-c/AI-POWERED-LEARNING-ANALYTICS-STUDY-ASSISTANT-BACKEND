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
