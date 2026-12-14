from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.database import Base, create_database_engine, get_db
from app.domains.auth.dependencies import get_current_user
from app.domains.documents.model import Document
from app.domains.study.model import StudyAttempt, StudyIndex, StudyPart, StudyQuiz, StudySection
from app.domains.users.model import User


NOW = datetime(2026, 12, 13, 8, tzinfo=UTC)


@pytest.fixture
def release_api(tmp_path):
    from app.domains.study import planning

    engine = create_database_engine(f"sqlite:///{tmp_path / 'releases.sqlite'}")
    Base.metadata.create_all(engine, tables=[
        User.__table__, Document.__table__, StudyIndex.__table__, StudySection.__table__,
        StudyPart.__table__, StudyQuiz.__table__, StudyAttempt.__table__,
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


def test_plan_requires_authentication_and_validates_filters(release_api):
    app, client, _ = release_api
    assert client.get("/study/plan", params={"document_id": 0}).status_code == 422
    app.dependency_overrides.pop(get_current_user)
    assert client.get("/study/plan").status_code == 401
