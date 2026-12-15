from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.domains.documents.model import Document
from app.domains.study.model import StudyAttempt, StudyIndex, StudyPart, StudyQuiz, StudySection

from .test_study_workflow import workspace  # noqa: F401


QUESTIONS = [{"topic_id": 1, "correct_choice_index": 0}]


def _add_attempts(db, owner_id, count):
    document = Document(owner_id=owner_id, original_filename="Notes.pdf", stored_filename="notes.pdf")
    db.add(document)
    db.flush()
    db.add(StudyIndex(document_id=document.id, status="ready", page_count=1, unreadable_pages=[], pages=[]))
    db.flush()
    section = StudySection(document_id=document.id, title="Filtering", start_page=1, end_page=1)
    db.add(section)
    db.flush()
    part = StudyPart(section_id=section.id, number=1, start_page=1, end_page=1, source=[])
    db.add(part)
    db.flush()

    stamp = datetime(2026, 12, 1, tzinfo=UTC)
    attempts = []
    for position in range(count):
        quiz = StudyQuiz(part_id=part.id, kind="retry" if position % 2 else "initial", questions=QUESTIONS)
        db.add(quiz)
        db.flush()
        # A newer timestamp on a lower ID tests ordering as well as the ID tie-breaker.
        created_at = stamp + timedelta(days=1) if position == 0 else stamp
        attempt = StudyAttempt(quiz_id=quiz.id, answers=[0], correct_answers=1, total_questions=1, created_at=created_at)
        db.add(attempt)
        attempts.append(attempt)
    db.flush()
    return document.id, section.id, part.id, [attempt.id for attempt in attempts]


def test_guided_attempts_page_by_timestamp_and_filter_without_exposing_other_users(workspace):
    client, engine = workspace
    with Session(engine) as db:
        document, section, part, attempts = _add_attempts(db, owner_id=1, count=22)
        another, _, _, _ = _add_attempts(db, owner_id=1, count=1)
        private, _, _, private_attempts = _add_attempts(db, owner_id=2, count=1)
        db.commit()

    path = "/study/attempts"
    first = client.get(path, params={"document_id": document})
    assert first.status_code == 200, first.text
    page = first.json()
    expected = [attempts[0], *reversed(attempts[1:])]
    assert [item["id"] for item in page["items"]] == expected[:20]
    assert page["next_cursor"] == expected[19]
    assert page["items"][0]["section_id"] == section
    assert page["items"][0]["part_id"] == part

    # Inserting a new attempt should not shift the next page.
    with Session(engine) as db:
        quiz = StudyQuiz(part_id=part, kind="retry", questions=QUESTIONS)
        db.add(quiz)
        db.flush()
        db.add(StudyAttempt(quiz_id=quiz.id, answers=[0], correct_answers=1, total_questions=1))
        db.commit()
    rest = client.get(path, params={"document_id": document, "cursor": page["next_cursor"]}).json()
    assert [item["id"] for item in rest["items"]] == expected[20:]
    assert rest["next_cursor"] is None

    retries = client.get(path, params={"document_id": document, "kind": "retry"}).json()["items"]
    assert len(retries) == 12
    assert all(item["kind"] == "retry" and item["document_id"] == document for item in retries)
    assert client.get(path, params={"document_id": private}).status_code == 404
    assert client.get(path, params={"cursor": private_attempts[0]}).status_code == 404
    assert client.get(path, params={"cursor": attempts[0], "document_id": another}).status_code == 404


def test_dashboard_caps_recent_attempts_and_retains_pdf_upload_dates(workspace):
    client, engine = workspace
    with Session(engine) as db:
        document, _, _, _ = _add_attempts(db, owner_id=1, count=6)
        db.commit()

    response = client.get("/analytics/study")
    assert response.status_code == 200, response.text
    data = response.json()
    assert len(data["recent_attempts"]) == 5
    assert data["documents"][0]["id"] == document
    assert data["documents"][0]["created_at"]
