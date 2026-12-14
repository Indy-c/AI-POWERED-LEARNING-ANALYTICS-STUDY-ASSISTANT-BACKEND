from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base, create_database_engine, get_db
from app.core.security import hash_password
from app.domains.users.model import User
from app.main import app


EMAIL = "student@study-pilot-demo.org"
PASSWORD = "OrbitQuiz7!Moon"
NEW_PASSWORD = "RecallOcean6!Moon"


@pytest.fixture
def mailbox(monkeypatch):
    engine = create_database_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)

    def test_db():
        with Session(engine) as db:
            yield db

    messages = []
    monkeypatch.setitem(app.dependency_overrides, get_db, test_db)
    monkeypatch.setattr("app.domains.auth.email_delivery.can_send", lambda: True, raising=False)
    monkeypatch.setattr("app.domains.auth.email_delivery.send_action",
                        lambda email, purpose, token: messages.append((email, purpose, token)),
                        raising=False)
    app.state.limiter.reset()
    with TestClient(app) as client:
        yield client, messages, engine
    app.state.limiter.reset()
    engine.dispose()


def send(client, messages, path="/auth/register/start", email=EMAIL):
    assert client.post(path, json={"email": email}).status_code == 202
    return messages[-1][2]


def register(client, token, password=PASSWORD):
    return client.post("/users/register", json={
        "verification_token": token, "full_name": "Demo Student", "password": password,
    })


def login(client, password=PASSWORD):
    return client.post("/auth/login", json={"email": EMAIL, "password": password})


def test_signup_requires_a_real_inbox_and_creates_no_pending_user(mailbox):
    client, messages, engine = mailbox
    assert client.post("/auth/register/start", json={"email": "fake@example.com"}).status_code == 422
    assert client.post("/users/register", json={
        "email": EMAIL, "full_name": "Demo", "password": PASSWORD,
    }).status_code == 422
    token = send(client, messages)
    assert login(client).status_code == 401
    with Session(engine) as db:
        assert db.scalar(select(User)) is None
    assert register(client, token).status_code == 201
    assert register(client, token).status_code == 400
    assert login(client).status_code == 200


def test_resend_is_throttled_and_expired_tokens_do_not_work(mailbox):
    from app.domains.auth.model import EmailAction

    client, messages, engine = mailbox
    token = send(client, messages)
    assert client.post("/auth/register/start", json={"email": EMAIL}).status_code == 202
    assert len(messages) == 1
    with Session(engine) as db:
        action = db.scalar(select(EmailAction))
        assert action.token_hash != token
        action.created_at = datetime.now(UTC) - timedelta(minutes=31)
        action.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.commit()
    assert register(client, token).status_code == 400
    assert register(client, send(client, messages)).status_code == 201


def test_reset_has_generic_start_and_invalidates_old_session(mailbox):
    client, messages, _ = mailbox
    assert register(client, send(client, messages)).status_code == 201
    old_token = login(client).json()["access_token"]
    old_session = {"Authorization": f"Bearer {old_token}"}
    assert client.get("/users/me", headers=old_session).status_code == 200
    path = "/auth/password/reset/start"
    unknown = client.post(path, json={"email": "unknown@study-pilot-demo.org"})
    known = client.post(path, json={"email": EMAIL})
    assert known.status_code == unknown.status_code == 202
    assert known.json().keys() == unknown.json().keys()
    assert known.json()["message"] == unknown.json()["message"]
    assert len(known.json()["resend_key"]) == len(unknown.json()["resend_key"]) == 43
    reset_token = messages[-1][2]
    assert register(client, reset_token).status_code == 400
    reset = {"token": reset_token, "new_password": NEW_PASSWORD}
    assert client.post("/auth/password/reset/finish", json=reset).status_code == 204
    assert client.post("/auth/password/reset/finish", json=reset).status_code == 400
    assert client.get("/users/me", headers=old_session).status_code == 401
    assert login(client).status_code == 401
    assert login(client, NEW_PASSWORD).status_code == 200


def test_password_and_link_validation_does_not_echo_secrets(mailbox):
    client, _, _ = mailbox
    token = "A" * 43
    assert token not in client.post("/users/register", json={
        "verification_token": token,
    }).text
    assert PASSWORD not in client.post("/auth/password/reset/finish", json={
        "new_password": PASSWORD,
    }).text


def test_legacy_placeholder_and_unverified_addresses_cannot_use_password_login(mailbox):
    client, messages, engine = mailbox
    with Session(engine) as db:
        for address, verified in (("old@example.com", datetime.now(UTC)), (EMAIL, None)):
            db.add(User(email=address, full_name="Legacy Student", hashed_password=hash_password(PASSWORD),
                        email_verified_at=verified))
        db.commit()
    for address in ("old@example.com", EMAIL):
        response = client.post("/auth/login", json={"email": address, "password": PASSWORD})
        assert response.status_code == 401
        assert response.json() == {"detail": "Invalid email or password"}
        assert client.post("/auth/password/reset/start", json={"email": address}).status_code == 202
    assert messages == []


def test_email_delivery_requires_configuration_and_does_not_create_a_user(mailbox, monkeypatch):
    client, messages, engine = mailbox
    monkeypatch.setattr("app.domains.auth.email_delivery.can_send", lambda: False)
    assert client.get("/auth/password-email/config").json() == {"enabled": False}
    assert client.post("/auth/register/start", json={"email": EMAIL}).status_code == 503
    assert messages == []
    with Session(engine) as db:
        assert db.scalar(select(User)) is None


def test_registration_preserves_the_actual_delivery_address(mailbox):
    client, messages, _ = mailbox
    address = "Preview.Student@study-pilot-demo.org"
    token = send(client, messages, email=address)
    assert messages[-1][0] == address
    response = register(client, token)
    assert response.status_code == 201
    assert response.json()["email"] == address


def test_only_the_requesting_browser_can_rotate_an_unexpired_email_link(mailbox):
    from app.domains.auth.model import EmailAction

    client, messages, engine = mailbox
    path = "/auth/register/start"
    first = client.post(path, json={"email": EMAIL})
    key = first.json()["resend_key"]
    original = messages[-1][2]
    with Session(engine) as db:
        db.scalar(select(EmailAction)).created_at = datetime.now(UTC) - timedelta(minutes=2)
        db.commit()
    assert client.post(path, json={"email": EMAIL}).status_code == 202
    assert client.post(path, json={"email": EMAIL, "resend_key": "Z" * 43}).status_code == 202
    assert len(messages) == 1
    assert client.post(path, json={"email": EMAIL, "resend_key": key}).status_code == 202
    assert len(messages) == 2
    assert register(client, original).status_code == 400
    assert register(client, messages[-1][2]).status_code == 201
