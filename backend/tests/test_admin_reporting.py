import importlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base, create_database_engine, get_db
from app.domains.admin import model
from app.domains.admin.router import router
from app.domains.documents.model import Document
from app.domains.tutor.model import TutorTurn
from app.domains.users.model import User

MIGRATION = importlib.import_module("migrations.versions.b7e3c1245fa9_add_admin_reporting")


@pytest.fixture
def workspace(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret_key", "admin-test-only")
    engine = create_database_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    turns = TutorTurn.__table__
    try:
        with engine.begin() as connection:
            Base.metadata.create_all(connection, tables=[User.__table__, Document.__table__, turns])
            with Operations.context(MigrationContext.configure(connection)):
                MIGRATION.upgrade()

        with Session(engine) as db:
            db.add_all([
                User(id=1, email="ada@example.test", full_name="Ada Student", hashed_password="test"),
                User(id=2, email="user_2@example.test", full_name="Other Student", hashed_password="test"),
                User(id=3, email="ops@example.test", full_name="Operator", hashed_password="test", role="admin"),
                User(id=4, email="off@example.test", full_name="Inactive Admin", hashed_password="test", role="admin", is_active=False),
            ])
            db.flush()
            db.add_all([
                Document(id=10, owner_id=1, original_filename="private-filename.pdf", stored_filename="hidden", extracted_text="Private PDF"),
                Document(id=20, owner_id=2, original_filename="other.pdf", stored_filename="hidden"),
            ])
            db.flush()
            db.add_all([
                TutorTurn(id=100, document_id=10, question="Private question", answer="  Answer\nexactly  ",
                          sources=[{"page": 1, "quote": "Unshared quote"}, {"page": 4, "quote": "  Chosen\nquote  "}]),
                TutorTurn(id=200, document_id=20, question="Other question", answer="Other answer", sources=[]),
            ])
            db.commit()

        app = FastAPI()
        app.include_router(router)

        def test_db():
            with Session(engine) as db:
                yield db

        app.dependency_overrides[get_db] = test_db
        with TestClient(app) as client:
            yield SimpleNamespace(client=client, engine=engine, turns=turns)
    finally:
        engine.dispose()


def authorization(user_id, version=0, **claims):
    token = jwt.encode(
        {"sub": str(user_id), "session_version": version, **claims},
        settings.jwt_secret_key, algorithm=settings.jwt_algorithm,
    )
    return {"Authorization": f"Bearer {token}"}


def submit(workspace, user_id=1, **fields):
    body = dict(document_id=10, category="incorrect_answer", note="Please check this.")
    body.update(fields)
    return workspace.client.post("/reports", headers=authorization(user_id), json=body)


def admin_request(workspace, method, path, **kwargs):
    return workspace.client.request(method, path, headers=authorization(3), **kwargs)


def test_report_ownership_and_validation(workspace):
    assert submit(workspace, user_id=2).status_code == 404
    assert submit(workspace, tutor_turn_id=200).status_code == 404
    assert submit(workspace, tutor_turn_id=999).status_code == 404
    assert submit(workspace, user_id=3).status_code == 403
    for fields in (
        {"evidence_choice": "answer"},
        {"tutor_turn_id": 100, "evidence_choice": "source"},
        {"tutor_turn_id": 100, "evidence_choice": "source", "evidence_index": 2},
        {"tutor_turn_id": 100, "evidence_choice": "answer", "evidence_index": 0},
        {"tutor_turn_id": 100, "evidence_index": 0},
        {"evidence_text": "untrusted evidence"},
        {"note": "  "},
    ):
        assert submit(workspace, **fields).status_code == 422, fields
    assert admin_request(workspace, "GET", "/admin/reports").json()["items"] == []


def test_admin_sees_only_exact_consented_evidence(workspace):
    for fields in (
        {"tutor_turn_id": 100},
        {"tutor_turn_id": 100, "evidence_choice": "answer"},
        {"tutor_turn_id": 100, "evidence_choice": "source", "evidence_index": 1},
    ):
        response = submit(workspace, **fields)
        assert response.status_code == 201
        assert response.json()["status"] == "pending"
        assert "evidence_text" not in response.json()

    with Session(workspace.engine) as db:
        db.execute(workspace.turns.update().where(workspace.turns.c.id == 100).values(answer="Changed", sources=[]))
        db.commit()

    response = admin_request(workspace, "GET", "/admin/reports")
    assert response.headers["cache-control"] == "private, no-store"
    items = response.json()["items"]
    assert [(item["evidence_choice"], item["evidence_text"], item["evidence_page"]) for item in reversed(items)] == [
        (None, None, None), ("answer", "  Answer\nexactly  ", None), ("source", "  Chosen\nquote  ", 4),
    ]
    for private in ("Private PDF", "Private question", "private-filename", "Unshared quote", "Changed", "file_path", "tutor_turn_id"):
        assert private not in response.text
    assert workspace.client.get("/reports/me", headers=authorization(2)).json() == []
    mine = workspace.client.get("/reports/me", headers=authorization(1), params={"limit": 2})
    assert [item["id"] for item in mine.json()] == [item["id"] for item in items[:2]]
    assert "evidence_text" not in mine.text


@pytest.mark.parametrize("resource", ["turn", "document", "reporter"])
def test_report_cascades_on_delete(workspace, resource):
    assert submit(workspace, tutor_turn_id=100, evidence_choice="answer").status_code == 201
    with Session(workspace.engine) as db:
        if resource == "turn":
            db.execute(workspace.turns.delete().where(workspace.turns.c.id == 100))
        elif resource == "document":
            db.execute(sa.delete(Document).where(Document.id == 10))
        else:
            # Keep the document to independently exercise the report's user FK.
            db.execute(sa.update(Document).where(Document.id == 10).values(owner_id=2))
            db.execute(sa.delete(User).where(User.id == 1))
        db.commit()
    assert admin_request(workspace, "GET", "/admin/reports").json()["items"] == []


def test_admin_gate_uses_active_database_role(workspace):
    assert workspace.client.get("/admin/stats").status_code == 401
    for headers, expected in ((authorization(1, role="admin"), 403), (authorization(4), 401)):
        for method, path, body in (
            ("GET", "/admin/stats", None), ("GET", "/admin/students", None),
            ("GET", "/admin/reports", None),
            ("PATCH", "/admin/students/1/status", {"is_active": False}),
            ("PATCH", "/admin/reports/1", {"status": "dismissed", "reason": "Reviewed"}),
        ):
            assert workspace.client.request(method, path, headers=headers, json=body).status_code == expected
    assert admin_request(workspace, "GET", "/admin/stats").status_code == 200


def test_student_search_and_status_changes_invalidate_sessions(workspace):
    response = admin_request(workspace, "GET", "/admin/students", params={"q": "ADA"})
    assert [item["id"] for item in response.json()["items"]] == [1]
    assert "hashed_password" not in response.text
    assert [item["id"] for item in admin_request(workspace, "GET", "/admin/students", params={"q": "_"}).json()["items"]] == [2]
    assert admin_request(workspace, "GET", "/admin/students", params={"limit": 1}).json()["has_more"]
    assert admin_request(workspace, "PATCH", "/admin/students/3/status", json={"is_active": False}).status_code == 404
    for state in (False, False, True):
        response = admin_request(workspace, "PATCH", "/admin/students/1/status", json={"is_active": state})
        assert response.status_code == 200
        assert response.json()["is_active"] is state
        assert workspace.client.get("/reports/me", headers=authorization(1)).status_code == 401

    with Session(workspace.engine) as db:
        assert db.get(User, 1).session_version == 2
        assert [row.action for row in db.scalars(sa.select(model.AdminAction).order_by(model.AdminAction.id))] == [
            "student_deactivated", "student_reactivated",
        ]
    assert workspace.client.get("/reports/me", headers=authorization(1, 2)).status_code == 200


@pytest.mark.parametrize("status", ["reviewed", "dismissed"])
def test_report_decision_requires_reason_and_audits_only_metadata(workspace, status):
    report_id = submit(workspace).json()["id"]
    path = f"/admin/reports/{report_id}"
    assert admin_request(workspace, "PATCH", path, json={"status": status, "reason": " "}).status_code == 422
    reason = "Internal review notes"
    response = admin_request(workspace, "PATCH", path, json={"status": status, "reason": reason})
    assert response.status_code == 200
    assert response.json()["decision_reason"] == reason
    assert admin_request(workspace, "PATCH", path, json={"status": status, "reason": "Other"}).status_code == 409
    assert admin_request(workspace, "GET", "/admin/reports", params={"status": "pending"}).json()["items"] == []
    mine = workspace.client.get("/reports/me", headers=authorization(1))
    assert mine.json()[0]["status"] == status
    assert reason not in mine.text
    with Session(workspace.engine) as db:
        row = db.scalars(sa.select(model.AdminAction)).one()
        assert (row.admin_id, row.action, row.target_id) == (3, f"report_{status}", report_id)
        assert set(model.AdminAction.__table__.columns.keys()) == {"id", "admin_id", "action", "target_id", "created_at"}


def test_ai_telemetry_has_no_content_and_counts_attempts_failures_latency(workspace, monkeypatch):
    from app.domains.admin import telemetry

    monkeypatch.setattr(telemetry, "SessionLocal", lambda: Session(workspace.engine))
    clock = iter([0, 0.100, 0, 0.300, 0, 0.200])
    monkeypatch.setattr(telemetry, "perf_counter", lambda: next(clock))
    with telemetry.track_ai_call("tutor"):
        pass
    with pytest.raises(RuntimeError, match="private provider message"), telemetry.track_ai_call("tutor"):
        raise RuntimeError("private provider message")
    with telemetry.track_ai_call("summary"):
        pass
    with Session(workspace.engine) as db:
        metric = model.AICall
        assert set(metric.__table__.columns.keys()) == {"id", "operation", "succeeded", "elapsed_ms", "created_at"}
        db.add(metric(operation="summary", succeeded=False, elapsed_ms=99, created_at=datetime.now(timezone.utc) - timedelta(days=31)))
        db.commit()

    stats = admin_request(workspace, "GET", "/admin/stats").json()
    assert (stats["students"], stats["active_students"], stats["documents"], stats["pending_reports"]) == (2, 2, 2, 0)
    assert stats["ai"] == {
        "window_days": 30, "calls": 3, "failures": 1, "average_latency_ms": 200,
        "operations": [
            {"operation": "summary", "calls": 1, "failures": 0, "average_latency_ms": 200},
            {"operation": "tutor", "calls": 2, "failures": 1, "average_latency_ms": 200},
        ],
    }


def test_telemetry_sink_failure_does_not_change_provider_result(monkeypatch, caplog):
    from app.domains.admin import telemetry

    def unavailable():
        raise sa.exc.OperationalError("private statement", {}, Exception("private connection"))

    monkeypatch.setattr(telemetry, "SessionLocal", unavailable)
    with telemetry.track_ai_call("tutor"):
        result = "answer"
    assert result == "answer"
    assert "private" not in caplog.text


def test_release_migration_downgrades_only_its_tables(tmp_path, monkeypatch):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = sa.URL.create("sqlite", database=str(tmp_path / "admin-release.db"))
    monkeypatch.setattr(settings, "database_url", url.render_as_string())
    engine = sa.create_engine(url)
    try:
        tutor_revision, admin_revision = "a92b684df127", "b7e3c1245fa9"
        command.upgrade(config, tutor_revision)
        before = set(sa.inspect(engine).get_table_names())
        command.upgrade(config, admin_revision)
        assert set(sa.inspect(engine).get_table_names()) == before | {"content_reports", "admin_actions", "ai_calls"}
        command.downgrade(config, tutor_revision)
        assert set(sa.inspect(engine).get_table_names()) == before
    finally:
        engine.dispose()
