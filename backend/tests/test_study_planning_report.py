import csv
import io
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.database import Base, create_database_engine, get_db
from app.domains.auth.dependencies import get_current_user
from app.domains.documents.model import Document
from app.domains.quizzes.model import QuizAttempt
from app.domains.study.model import StudyAttempt, StudyIndex, StudyPart, StudyQuiz, StudySection
from app.domains.users.model import User


NOW = datetime(2026, 12, 13, 8, tzinfo=UTC)


@pytest.fixture
def release_api(tmp_path, monkeypatch):
    from app.domains.study import planning, study_activity_report

    monkeypatch.setattr(study_activity_report, "_now", lambda: NOW)
    engine = create_database_engine(f"sqlite:///{tmp_path / 'releases.sqlite'}")
    Base.metadata.create_all(engine, tables=[
        User.__table__, Document.__table__, StudyIndex.__table__, StudySection.__table__,
        StudyPart.__table__, StudyQuiz.__table__, StudyAttempt.__table__, QuizAttempt.__table__,
    ])
    with Session(engine) as db:
        db.add_all([User(id=i, full_name=f"Learner {i}", email=f"test{i}@example.test",
                         hashed_password="fixture") for i in (1, 2)])
        db.commit()

    def test_db():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    app.include_router(planning.router)
    app.dependency_overrides[get_db] = test_db
    app.dependency_overrides[get_current_user] = lambda: User(id=1)
    with TestClient(app) as client:
        yield app, client, engine
    engine.dispose()


def document(db, owner=1):
    row = Document(owner_id=owner, original_filename=f"Notes {owner}.pdf", stored_filename="fixture.pdf")
    db.add(row)
    db.flush()
    db.add(StudyIndex(document_id=row.id, status="ready", page_count=12, unreadable_pages=[12], pages=[]))
    db.flush()
    return row.id


def section(db, doc, page, *, prepared=True):
    row = StudySection(document_id=doc, title=f"Section {page}", start_page=page, end_page=page)
    db.add(row)
    db.flush()
    part = None
    if prepared:
        part = StudyPart(section_id=row.id, number=1, start_page=page, end_page=page, source=[],
                         lesson={"objectives": [{"id": i, "title": f"Topic {i}"} for i in (1, 2, 3)]})
        db.add(part)
        db.flush()
    return row.id, part.id if part else None


def guided(db, part, stamp, answers, *, kind="initial", topics=(1, 2, 3)):
    row = StudyQuiz(part_id=part, kind=kind, created_at=stamp,
                    questions=[{"topic_id": i, "correct_choice_index": 0} for i in topics])
    db.add(row)
    db.flush()
    if answers is not None:
        db.add(StudyAttempt(quiz_id=row.id, created_at=stamp, answers=answers,
                            correct_answers=answers.count(0), total_questions=len(answers)))


def whole(db, doc, stamp, *, user_id=1):
    db.add(QuizAttempt(user_id=user_id, document_id=doc, created_at=stamp,
                       total_questions=2, correct_answers=1, score_percentage=50))


def test_plan_prioritizes_pending_then_miss_count_and_recency_and_skips_unreadable(release_api):
    _, client, engine = release_api
    with Session(engine) as db:
        doc, private = document(db), document(db, owner=2)
        old_review, old_part = section(db, doc, 1)
        heavy_review, heavy_part = section(db, doc, 2)
        new_review, new_part = section(db, doc, 3)
        pending, pending_part = section(db, doc, 4)
        section(db, doc, 12, prepared=False)
        next_section, _ = section(db, doc, 5, prepared=False)
        section(db, doc, 6)
        _, private_part = section(db, private, 1)
        guided(db, private_part, NOW, None)
        guided(db, old_part, NOW - timedelta(days=2), [1, 0, 0])
        guided(db, heavy_part, NOW - timedelta(days=3), [1, 1, 0])
        guided(db, new_part, NOW - timedelta(days=1), [0, 0, 1])
        guided(db, pending_part, NOW, None)
        db.commit()

    response = client.get("/study/plan")
    assert response.status_code == 200, response.text
    actions = response.json()["actions"]
    assert [(a["kind"], a["section_id"]) for a in actions] == [
        ("resume", pending), ("review", heavy_review), ("review", new_review),
        ("review", old_review), ("start", next_section),
    ]
    assert actions[1]["missed_topics"] == ["Topic 1", "Topic 2"]
    assert actions[1]["document_title"] == "Notes 1.pdf"
    assert actions[1]["part_id"] == heavy_part
    assert actions[1]["section_title"] == "Section 2"
    assert actions[-1]["part_id"] is None
    assert all(a["reason"] and a["document_id"] == doc for a in actions)

    with Session(engine) as db:
        guided(db, heavy_part, NOW, [0, 1], kind="retry", topics=(1, 2))
        guided(db, new_part, NOW, [0], kind="retry", topics=(3,))
        db.commit()
    actions = client.get("/study/plan", params={"document_id": doc}).json()["actions"]
    assert [a["missed_topics"] for a in actions if a["kind"] == "review"] == [["Topic 2"], ["Topic 1"]]
    assert new_review not in [a["section_id"] for a in actions]
    assert client.get("/study/plan", params={"document_id": private}).status_code == 404


def test_report_buckets_local_days_separates_attempts_and_carries_review_balance(release_api):
    _, client, engine = release_api
    # In Bangkok the 7-day window opens Dec 7 at midnight (Dec 6 at 17:00 UTC).
    start = datetime(2026, 12, 6, 17, tzinfo=UTC)
    with Session(engine) as db:
        doc, other, private = document(db), document(db), document(db, owner=2)
        _, part = section(db, doc, 1)
        _, another_part = section(db, doc, 2)
        _, private_part = section(db, private, 1)
        guided(db, part, start - timedelta(seconds=1), [1, 0, 0])
        guided(db, part, start, [0], kind="retry", topics=(1,))
        guided(db, another_part, start, [0, 1, 0])
        guided(db, another_part, NOW, [1], kind="retry", topics=(2,))
        guided(db, another_part, NOW, None, kind="retry", topics=(2,))
        guided(db, private_part, start, [1, 0, 0])
        whole(db, doc, start)
        whole(db, other, NOW)
        whole(db, private, NOW, user_id=2)
        whole(db, private, NOW)  # A mismatched legacy row must not leak.
        whole(db, doc, NOW, user_id=2)
        whole(db, doc, start - timedelta(seconds=1))
        whole(db, doc, datetime(2026, 12, 13, 17, tzinfo=UTC))
        db.commit()

    path = "/analytics/study/report"
    response = client.get(path, params={"days": 7, "timezone": "Asia/Bangkok", "document_id": doc})
    assert response.status_code == 200, response.text
    report = response.json()
    assert {key: report[key] for key in ("days", "timezone", "document_id", "start_date", "end_date")} == {
        "days": 7, "timezone": "Asia/Bangkok", "document_id": doc,
        "start_date": "2026-12-07", "end_date": "2026-12-13",
    }
    assert report["attempts"] == {"initial": 1, "retry": 2, "document_quiz": 1}
    assert report["review_progress"] == {"opening": 1, "newly_missed": 1, "resolved": 1, "needs_review": 1}
    assert len(report["daily"]) == 7
    assert report["daily"][0] == {
        "date": "2026-12-07", "initial": 1, "retry": 1, "document_quiz": 1,
        "newly_missed": 1, "resolved": 1, "needs_review": 1,
    }
    assert report["daily"][1]["needs_review"] == 1
    assert report["daily"][-1]["retry"] == 1
    assert client.get(path, params={"days": 7, "timezone": "Asia/Bangkok"}).json()["attempts"]["document_quiz"] == 2
    assert client.get(path, params={"days": 30, "timezone": "Asia/Bangkok"}).json()["attempts"]["initial"] == 2
    assert len(client.get(path, params={"days": 90}).json()["daily"]) == 90
    assert client.get(path, params={"document_id": private}).status_code == 404


def test_routes_require_auth_and_validate_filters(release_api):
    app, client, _ = release_api
    path = "/analytics/study/report"
    assert client.get(path, params={"days": 8}).status_code == 422
    assert client.get(path, params={"timezone": "Invalid/Timezone"}).status_code == 422
    assert client.get("/study/plan", params={"document_id": 0}).status_code == 422
    app.dependency_overrides.pop(get_current_user)
    assert client.get("/study/plan").status_code == 401
    assert client.get(path).status_code == 401


def test_export_matches_filtered_attempt_counts_and_escapes_document_and_section_titles(release_api):
    _, client, engine = release_api
    start = datetime(2026, 12, 6, 17, tzinfo=UTC)
    end = datetime(2026, 12, 13, 17, tzinfo=UTC)
    dangerous_name = '  =SUM("x",1).pdf'
    dangerous_section = '\t@SUM("x",2)\nSection'
    with Session(engine) as db:
        doc, other, private = document(db), document(db), document(db, owner=2)
        section_id, part = section(db, doc, 1)
        _, private_part = section(db, private, 2)
        db.get(Document, doc).original_filename = dangerous_name
        db.get(StudySection, section_id).title = dangerous_section
        guided(db, part, start - timedelta(seconds=1), [1], topics=(1,))
        guided(db, part, start, [1, 0, 0])
        guided(db, part, NOW, [0], kind="retry", topics=(1,))
        guided(db, part, NOW, None, kind="retry", topics=(2,))
        guided(db, private_part, start, [0, 0, 0])
        whole(db, doc, start)
        whole(db, doc, start + timedelta(hours=1))
        whole(db, doc, start - timedelta(seconds=1))
        whole(db, doc, end)
        whole(db, doc, NOW, user_id=2)
        whole(db, other, NOW)
        whole(db, private, NOW)
        db.commit()

    path = "/analytics/study/report"
    params = {"days": 7, "timezone": "Asia/Bangkok", "document_id": doc}
    response = client.get(f"{path}/export", params=params)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"] == 'attachment; filename="study-attempts-2026-12-07-2026-12-13.csv"'
    assert response.content.startswith(b"\xef\xbb\xbf")
    lines = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"), newline=""))
    assert lines.fieldnames == [
        "attempt_id", "submitted_at", "timezone", "kind", "document_id", "document_title",
        "section_id", "section_title", "part_id", "part_number", "correct_count", "question_count", "score_percentage",
    ]
    rows = list(lines)
    assert Counter(row["kind"] for row in rows) == client.get(path, params=params).json()["attempts"]
    assert len({(row["kind"], row["attempt_id"]) for row in rows}) == len(rows) == 4
    assert all(row["document_id"] == str(doc) and row["document_title"] == "'" + dangerous_name for row in rows)
    assert all(row["timezone"] == "Asia/Bangkok" for row in rows)
    assert [row["submitted_at"] for row in rows] == [
        "2026-12-13T15:00:00+07:00", "2026-12-07T01:00:00+07:00",
        "2026-12-07T00:00:00+07:00", "2026-12-07T00:00:00+07:00",
    ]
    guided_rows = [row for row in rows if row["kind"] != "document_quiz"]
    assert all(row["section_title"] == "'" + dangerous_section and row["part_id"] == str(part) for row in guided_rows)
    assert [(row["correct_count"], row["question_count"]) for row in guided_rows] == [("1", "1"), ("2", "3")]
    whole_rows = [row for row in rows if row["kind"] == "document_quiz"]
    assert all(not row["section_id"] and not row["part_id"] and float(row["score_percentage"]) == 50 for row in whole_rows)

    unfiltered = client.get(f"{path}/export", params={"days": 7, "timezone": "Asia/Bangkok"})
    unfiltered_rows = list(csv.DictReader(io.StringIO(unfiltered.content.decode("utf-8-sig"))))
    assert len(unfiltered_rows) == 5
    assert {row["document_id"] for row in unfiltered_rows} == {str(doc), str(other)}
    assert client.get(f"{path}/export", params={**params, "document_id": private}).status_code == 404


def test_export_validates_filters_and_returns_only_header_for_no_attempts(release_api):
    app, client, _ = release_api
    path = "/analytics/study/report/export"
    no_activity = client.get(path, params={"days": 90, "timezone": "UTC"})
    assert no_activity.status_code == 200
    assert len(no_activity.text.splitlines()) == 1
    assert client.get(path, params={"days": 5}).status_code == 422
    assert client.get(path, params={"timezone": "Invalid/Timezone"}).status_code == 422
    app.dependency_overrides.pop(get_current_user)
    assert client.get(path).status_code == 401
