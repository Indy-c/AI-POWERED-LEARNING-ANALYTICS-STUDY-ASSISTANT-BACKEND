from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.database import Base, create_database_engine, get_db
from app.domains.auth.dependencies import get_current_user
from app.main import app


@pytest.fixture
def browser(tmp_path, monkeypatch):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'workspace.sqlite'}")
    Base.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    user = SimpleNamespace(
        id=19, full_name="Test User", email="user@studypilot.com", role="admin",
        is_active=True, has_password=True, google_connected=False, created_at=now, updated_at=now,
    )

    def database():
        with Session(engine) as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_db, database)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, user
    engine.dispose()


def test_learning_routes_are_student_only(browser):
    client, user = browser
    for role in ("admin", "unsupported"):
        user.role = role
        for path, verbs in app.openapi()["paths"].items():
            if path.split("/")[1] not in {
                "documents", "ai", "quizzes", "flashcards", "analytics", "roadmap", "study"
            }:
                continue
            for verb, operation in verbs.items():
                target = path
                for param in operation.get("parameters", []):
                    if param["in"] == "path":
                        target = target.replace("{" + param["name"] + "}", "1")
                response = client.request(verb.upper(), target)
                assert response.status_code == 403, (verb, target, response.status_code)


def test_current_user_is_shared_but_student_cannot_use_admin_routes(browser):
    client, user = browser
    for role in ("admin", "student"):
        user.role = role
        assert client.get("/users/me").json()["role"] == role
    assert client.get("/documents").status_code == 200
    for path in ("/admin/stats", "/admin/students", "/admin/actions", "/admin/health", "/admin/storage"):
        assert client.get(path).status_code == 403


def test_monitoring_uses_admin_only_private_routes(browser):
    client, _ = browser
    assert client.get("/admin/storage?days=8").status_code == 422
    for path in ("/admin/storage?days=90", "/admin/health"):
        result = client.get(path)
        assert result.status_code == 200
        assert result.headers["Cache-Control"] == "private, no-store"
        assert "file_path" not in result.text
    assert len(client.get("/admin/health").json()["services"]) == 5
