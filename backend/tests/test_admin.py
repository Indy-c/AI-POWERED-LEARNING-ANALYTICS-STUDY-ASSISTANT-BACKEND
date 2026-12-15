from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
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
from app.domains.quizzes.model import QuizAttempt
from app.domains.study.model import StudyAttempt, StudyIndex, StudyPart, StudyQuiz, StudySection
from app.domains.users.router import router as user_router
from app.domains.users.model import User


@pytest.fixture
def workspace(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret_key", "admin-test-only")
    engine = create_database_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            db.add_all([
                User(id=1, email="ada@example.com", full_name="Ada Student", hashed_password="test"),
                User(id=2, email="user_2@example.test", full_name="Other Student", hashed_password="test"),
                User(id=3, email="ops@example.test", full_name="Operator", hashed_password="test", role="admin"),
                User(id=4, email="off@example.test", full_name="Inactive Admin", hashed_password="test", role="admin", is_active=False),
            ])
            db.flush()
            db.add_all([
                Document(id=10, owner_id=1, original_filename="private-filename.pdf", stored_filename="hidden", extracted_text="Private PDF"),
                Document(id=20, owner_id=2, original_filename="other.pdf", stored_filename="hidden"),
            ])
            db.commit()

        app = FastAPI()
        app.include_router(router)
        app.include_router(user_router)

        def test_db():
            with Session(engine) as db:
                yield db

        app.dependency_overrides[get_db] = test_db
        with TestClient(app) as client:
            yield SimpleNamespace(client=client, engine=engine)
    finally:
        engine.dispose()


def authorization(user_id, version=0, **claims):
    token = jwt.encode(
        {"sub": str(user_id), "session_version": version, **claims},
        settings.jwt_secret_key, algorithm=settings.jwt_algorithm,
    )
    return {"Authorization": f"Bearer {token}"}


def admin_request(workspace, method, path, **kwargs):
    return workspace.client.request(method, path, headers=authorization(3), **kwargs)


def test_admin_gate_uses_active_database_role(workspace):
    assert workspace.client.get("/admin/stats").status_code == 401
    for headers, expected in ((authorization(1, role="admin"), 403), (authorization(4), 401)):
        for method, path, body in (
            ("GET", "/admin/stats", None), ("GET", "/admin/students", None),
            ("GET", "/admin/actions", None),
            ("PATCH", "/admin/students/1/status", {"is_active": False}),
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
        assert workspace.client.get("/users/me", headers=authorization(1)).status_code == 401

    with Session(workspace.engine) as db:
        assert db.get(User, 1).session_version == 2
        assert [row.action for row in db.scalars(sa.select(model.AdminAction).order_by(model.AdminAction.id))] == [
            "student_deactivated", "student_reactivated",
        ]
    assert workspace.client.get("/users/me", headers=authorization(1, 2)).status_code == 200


def test_ai_telemetry_has_no_content_and_counts_attempts_failures_latency(workspace, monkeypatch):
    from app.domains.admin import telemetry

    monkeypatch.setattr(telemetry, "SessionLocal", lambda: Session(workspace.engine))
    clock = iter([0, 0.100, 0, 0.300, 0, 0.200])
    monkeypatch.setattr(telemetry, "perf_counter", lambda: next(clock))
    with telemetry.track_ai_call("study_quiz"):
        pass
    with pytest.raises(RuntimeError, match="private provider message"), telemetry.track_ai_call("study_quiz"):
        raise RuntimeError("private provider message")
    with telemetry.track_ai_call("summary"):
        pass
    with Session(workspace.engine) as db:
        metric = model.AICall
        assert set(metric.__table__.columns.keys()) == {"id", "operation", "succeeded", "elapsed_ms", "created_at"}
        db.add(metric(operation="summary", succeeded=False, elapsed_ms=99, created_at=datetime.now(timezone.utc) - timedelta(days=31)))
        db.commit()

    stats = admin_request(workspace, "GET", "/admin/stats").json()
    assert (stats["students"], stats["active_students"], stats["documents"], stats["quiz_attempts"]) == (2, 2, 2, 0)
    daily = stats["ai"].pop("daily")
    assert len(daily) == 30
    assert sum(day["calls"] for day in daily) == 3
    assert sum(day["failures"] for day in daily) == 1
    assert stats["ai"] == {
        "window_days": 30, "calls": 3, "failures": 1, "average_latency_ms": 200,
        "operations": [
            {"operation": "study_quiz", "calls": 2, "failures": 1, "average_latency_ms": 200},
            {"operation": "summary", "calls": 1, "failures": 0, "average_latency_ms": 200},
        ],
    }


def test_telemetry_sink_failure_does_not_change_provider_result(monkeypatch, caplog):
    from app.domains.admin import telemetry

    def unavailable():
        raise sa.exc.OperationalError("private statement", {}, Exception("private connection"))

    monkeypatch.setattr(telemetry, "SessionLocal", unavailable)
    with telemetry.track_ai_call("study_quiz"):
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


def test_admin_student_status_filter(workspace):
    admin_request(workspace, "PATCH", "/admin/students/2/status", json={"is_active": False})
    for status, expected in (("active", [1]), ("inactive", [2])):
        page = admin_request(workspace, "GET", "/admin/students", params={"status": status, "q": "Student"})
        assert [student["id"] for student in page.json()["items"]] == expected
    assert admin_request(workspace, "GET", "/admin/students?status=other").status_code == 422


def test_directory_sorts_before_pagination_with_stable_ties(workspace):
    first = datetime(2026, 10, 1, tzinfo=timezone.utc)
    last = first + timedelta(days=2)
    with Session(workspace.engine) as db:
        db.execute(sa.update(User).where(User.id == 1).values(created_at=first + timedelta(days=1)))
        db.execute(sa.update(User).where(User.id == 2).values(created_at=last, is_active=False))
        db.add_all([
            User(id=5, email="five@example.test", full_name="ada student", hashed_password="test",
                 created_at=last, is_active=False),
            User(id=6, email="six@example.test", full_name="Zoe Student", hashed_password="test", created_at=first),
        ])
        db.commit()

    def ids(**params):
        page = admin_request(workspace, "GET", "/admin/students", params=params).json()
        return [row["id"] for row in page["items"]]

    assert ids() == [5, 2, 1, 6]
    for sort, expected in (("registered", [6, 1, 2, 5]), ("name", [1, 5, 2, 6]), ("status", [1, 6, 2, 5])):
        assert ids(sort=sort, order="asc") == expected
        assert ids(sort=sort, order="desc") == expected[::-1]
        assert ids(sort=sort, order="asc", limit=2, offset=1) == expected[1:3]
    assert ids(q="Student", status="inactive", sort="name", order="asc") == [5, 2]


@pytest.mark.parametrize("params", [{"sort": "email"}, {"order": "newest"}])
def test_directory_rejects_unknown_sort_options(workspace, params):
    assert admin_request(workspace, "GET", "/admin/students", params=params).status_code == 422


def test_directory_sign_in_flags_are_private_on_list_change_and_noop(workspace):
    with Session(workspace.engine) as db:
        db.execute(sa.update(User).where(User.id == 2).values(hashed_password=None, google_subject="private-subject"))
        db.add(User(id=5, email="both@example.test", full_name="Both", hashed_password="private-hash",
                    google_subject="private-linked"))
        db.commit()

    fields = {"id", "email", "full_name", "is_active", "created_at", "has_password", "google_connected"}
    page = admin_request(workspace, "GET", "/admin/students")
    assert "private" not in page.text
    students = page.json()["items"]
    assert all(set(student) == fields for student in students)
    assert {s["id"]: (s["has_password"], s["google_connected"]) for s in students} == {
        1: (True, False), 2: (False, True), 5: (True, True),
    }
    for _ in range(2):
        response = admin_request(workspace, "PATCH", "/admin/students/2/status", json={"is_active": False})
        assert "private" not in response.text
        student = response.json()
        assert set(student) == fields
        assert student["has_password"] is False and student["google_connected"] is True


def test_directory_queries_do_not_fetch_credentials(workspace):
    from app.domains.admin import service

    # Inspect only directory result columns, not the operator's authentication query.
    columns = set()

    @sa.event.listens_for(workspace.engine, "after_cursor_execute")
    def capture_columns(conn, cursor, statement, parameters, context, executemany):
        columns.update(field[0] for field in cursor.description or ())

    with Session(workspace.engine) as db:
        service.list_students(db, "", None, 20, 0)
        service.set_student_status(db, 3, 1, False)
        service.set_student_status(db, 3, 1, False)
    assert "email" in columns
    assert columns.isdisjoint({"hashed_password", "google_subject"})


def test_admin_log_is_private_filtered_and_paginated(workspace):
    assert workspace.client.get("/admin/actions").status_code == 401
    for state in (False, False, True):
        admin_request(workspace, "PATCH", "/admin/students/1/status", json={"is_active": state})
    with Session(workspace.engine) as db:
        db.execute(sa.update(model.AdminAction).values(created_at=datetime(2026, 12, 1, 17, tzinfo=timezone.utc)))
        db.commit()

    def read(**params):
        return admin_request(workspace, "GET", "/admin/actions", params=params)

    page = read(limit=1)
    assert page.headers["cache-control"] == "private, no-store"
    assert page.json()["has_more"] is True
    first = page.json()["items"][0]
    assert first == {
        "id": 2, "action": "student_reactivated", "admin_id": 3, "admin_name": "Operator",
        "student_id": 1, "student_name": "Ada Student", "created_at": "2026-12-01T17:00:00Z",
    }
    assert read(offset=1, limit=1).json()["items"][0]["action"] == "student_deactivated"
    for q in ("Ada", "oper", "#1", "3"):
        assert len(read(q=q).json()["items"]) == 2
    for q in ("%", "Other", "#33", "a" * 255):
        assert not read(q=q).json()["items"]
    today = dict(timezone="Asia/Bangkok", from_date="2026-12-02", to_date="2026-12-02")
    assert read(action="student_reactivated", **today).json()["items"] == [first]
    assert not read(timezone="Asia/Bangkok", to_date="2026-12-01").json()["items"]
    assert read(from_date="2026-12-02", to_date="2026-12-01").status_code == 422
    assert read(action="other").status_code == 422
    assert read(timezone="not/a/zone").status_code == 422

    with Session(workspace.engine) as db:
        db.execute(sa.delete(Document).where(Document.owner_id == 1))
        db.execute(sa.delete(User).where(User.id == 1))
        db.execute(sa.update(model.AdminAction).values(admin_id=None))
        db.commit()
    row = read(q="#1").json()["items"][0]
    assert row["student_name"] is None and row["admin_id"] is None and row["admin_name"] is None


def add_guided_attempts(db, document_id, submissions):
    db.add(StudyIndex(document_id=document_id, status="ready", page_count=1, unreadable_pages=[], pages=[]))
    db.flush()
    section = StudySection(document_id=document_id, title="Private", start_page=1, end_page=1)
    db.add(section)
    db.flush()
    part = StudyPart(section_id=section.id, number=1, source=[], start_page=1, end_page=1)
    db.add(part)
    db.flush()
    for kind, when in submissions:
        quiz = StudyQuiz(kind=kind, part_id=part.id, questions=[])
        db.add(quiz)
        db.flush()
        db.add(StudyAttempt(quiz_id=quiz.id, answers=[0], total_questions=1, correct_answers=0, created_at=when))


def test_admin_activity_combines_attempts_and_uses_local_days(workspace, monkeypatch):
    from app.domains.admin import service

    now = datetime(2026, 12, 15, 18, tzinfo=timezone.utc)
    midnight = now - timedelta(hours=1)
    monkeypatch.setattr(service, "utc_now", lambda: now)
    with Session(workspace.engine) as db:
        db.execute(sa.update(User).values(created_at=midnight))
        db.execute(sa.update(Document).values(created_at=midnight - timedelta(seconds=1)))
        add_guided_attempts(db, 10, [("initial", midnight), ("retry", midnight)])
        for ago in (0, 29, 30):
            db.add(QuizAttempt(user_id=1, document_id=10, correct_answers=0, score_percentage=0,
                               total_questions=1, created_at=midnight - timedelta(days=ago)))
        db.commit()

    response = admin_request(workspace, "GET", "/admin/stats?timezone=Asia%2FBangkok")
    assert response.status_code == 200
    data = response.json()
    assert "reports" not in data and "pending_reports" not in data
    assert data["quiz_attempts"] == 5
    assert data["active_learners"] == 1
    days = data["daily_activity"]
    assert len(days) == 30
    assert days[-1] == {
        "date": "2026-12-16", "registrations": 2, "uploads": 0, "attempts": 3,
        "active_learners": 1, "guided_attempts": 2, "document_attempts": 1,
    }
    assert days[-2]["uploads"] == 2
    assert days[0]["attempts"] == 1
    assert sum(d["attempts"] for d in days) == 4
    assert "private" not in response.text.lower()
    assert admin_request(workspace, "GET", "/admin/stats?timezone=Unknown").status_code == 422


def test_stats_only_count_student_work_including_disabled_learners(workspace, monkeypatch):
    from app.domains.admin import service

    now = datetime(2026, 12, 15, 18, tzinfo=timezone.utc)
    monkeypatch.setattr(service, "utc_now", lambda: now)
    with Session(workspace.engine) as db:
        db.execute(sa.update(User).values(created_at=now))
        db.execute(sa.update(User).where(User.id == 2).values(is_active=False))
        db.execute(sa.update(Document).values(created_at=now))
        db.add(Document(id=30, owner_id=3, original_filename="private.pdf", stored_filename="hidden", created_at=now))
        db.flush()
        add_guided_attempts(db, 30, [("initial", now), ("retry", now)])
        add_guided_attempts(db, 20, [("initial", now - timedelta(days=8)), ("retry", now)])
        for user_id in (1, 3):
            db.add(QuizAttempt(user_id=user_id, document_id=user_id * 10, correct_answers=0,
                               score_percentage=0, total_questions=1, created_at=now))
        db.commit()

    stats = admin_request(workspace, "GET", "/admin/stats?days=7").json()
    assert (stats["students"], stats["active_students"], stats["documents"], stats["quiz_attempts"]) == (2, 1, 2, 3)
    assert stats["active_learners"] == 2
    assert stats["daily_activity"][-1] == {
        "date": "2026-12-15", "registrations": 2, "uploads": 2, "attempts": 2,
        "active_learners": 2, "document_attempts": 1, "guided_attempts": 1,
    }


@pytest.mark.parametrize("days, first", [(7, "2026-03-04"), (30, "2026-02-09"), (90, "2025-12-11")])
def test_stats_share_local_calendar_window_across_dst(workspace, monkeypatch, days, first):
    from app.domains.admin import service

    # New York midnight is 05:00 UTC before the spring transition and 04:00 afterwards.
    start = datetime.fromisoformat(first + "T05:00:00+00:00")
    now = datetime(2026, 3, 10, 16, tzinfo=timezone.utc)
    tick = timedelta(microseconds=1)
    monkeypatch.setattr(service, "utc_now", lambda: now)
    with Session(workspace.engine) as db:
        for when, student, elapsed in [(start - tick, 2, 999), (start, 1, 10), (now, 1, 21), (now + tick, 2, 999)]:
            db.add(QuizAttempt(user_id=student, document_id=student * 10, correct_answers=0,
                               score_percentage=0, total_questions=1, created_at=when))
            db.add(model.AICall(operation="quiz", succeeded=when == start, elapsed_ms=elapsed, created_at=when))
        db.add(model.AICall(operation="private", succeeded=False, elapsed_ms=999, created_at=now))
        db.commit()

    response = admin_request(workspace, "GET", "/admin/stats", params={"days": days, "timezone": "America/New_York"})
    assert response.status_code == 200
    stats = response.json()
    activity = stats["daily_activity"]
    ai = stats["ai"]
    assert len(activity) == len(ai["daily"]) == ai["window_days"] == days
    assert stats["quiz_attempts"] == 4 and stats["active_learners"] == 1
    assert [day["active_learners"] for day in activity] == [1] + [0] * (days - 2) + [1]
    assert sum(day["attempts"] for day in activity) == 2
    assert ai["daily"][0] == {"date": first, "calls": 1, "failures": 0}
    assert ai["daily"][-1] == {"date": "2026-03-10", "calls": 1, "failures": 1}
    assert [day["date"] for day in ai["daily"]] == [day["date"] for day in activity]
    assert all(day["calls"] == day["failures"] == 0 for day in ai["daily"][1:-1])
    assert (ai["calls"], ai["failures"], ai["average_latency_ms"]) == (2, 1, 15.5)
    assert ai["operations"] == [{"operation": "quiz", "calls": 2, "failures": 1, "average_latency_ms": 15.5}]
    assert "private" not in response.text


@pytest.mark.parametrize("days", [0, 8, 91, "week"])
def test_stats_reject_unsupported_windows(workspace, days):
    assert admin_request(workspace, "GET", "/admin/stats", params={"days": days}).status_code == 422


@pytest.mark.parametrize("start", ["d3f1c45a901b", "b7e3c1245fa9"])
def test_admin_cleanup_keeps_student_work_and_operations(tmp_path, monkeypatch, start):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = sa.URL.create("sqlite", database=str(tmp_path / "upgrade.db"))
    monkeypatch.setattr(settings, "database_url", url.render_as_string())
    engine = create_database_engine(url.render_as_string())
    try:
        command.upgrade(config, start)
        with Session(engine) as db:
            db.add(User(id=1, email="person@example.test", full_name="Student", hashed_password="unused"))
            db.flush()
            db.add(Document(id=1, owner_id=1, original_filename="lesson.pdf", stored_filename="file.pdf"))
            db.flush()
            db.add(QuizAttempt(user_id=1, document_id=1, total_questions=1, correct_answers=1, score_percentage=100))
            if start == "b7e3c1245fa9":
                for label in ("tutor", "summary"):
                    db.add(model.AICall(operation=label, succeeded=True, elapsed_ms=15))
                for action in ("report_reviewed", "report_dismissed", "student_reactivated"):
                    db.add(model.AdminAction(target_id=1, action=action))
            db.commit()
        command.upgrade(config, "head")
        tables = set(sa.inspect(engine).get_table_names())
        assert {"admin_actions", "ai_calls"} <= tables
        assert not {"content_reports", "tutor_turns"} & tables
        existing = start == "b7e3c1245fa9"
        with Session(engine) as db:
            assert db.get(User, 1).full_name == "Student"
            assert db.get(Document, 1).original_filename == "lesson.pdf"
            assert db.scalar(sa.select(QuizAttempt.score_percentage)) == 100
            assert db.scalars(sa.select(model.AICall.operation)).all() == (["summary"] if existing else [])
            assert db.scalars(sa.select(model.AdminAction.action)).all() == (["student_reactivated"] if existing else [])
        command.downgrade(config, "b7e3c1245fa9")
        assert {"content_reports", "tutor_turns"} <= set(sa.inspect(engine).get_table_names())
        command.upgrade(config, "head")
    finally:
        engine.dispose()
