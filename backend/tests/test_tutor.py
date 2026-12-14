import json
from contextlib import contextmanager
from types import SimpleNamespace

import fitz
import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base, create_database_engine, get_db
from app.core.rate_limit import limiter
from app.domains.ai_generation import service as ai
from app.domains.auth.dependencies import get_current_user
from app.domains.documents.model import Document
from app.domains.study.model import StudyIndex
from app.domains.tutor.model import TutorTurn
from app.domains.tutor.router import router
from app.domains.users.model import User

URL = "/documents/10/tutor"
PHOTO = "Photosynthesis   converts sunlight into chemical energy."


def make_pdf(*texts):
    with fitz.open() as pdf:
        for text in texts:
            page = pdf.new_page()
            if text:
                page.insert_text((72, 72), text)
        return pdf.tobytes()


@pytest.fixture
def tutor(monkeypatch):
    app = FastAPI()
    app.state.limiter = limiter
    app.include_router(router)

    engine = create_database_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for owner in (1, 2):
            db.add(User(id=owner, email=f"test{owner}@example.com", full_name="Student", hashed_password="test"))
        db.flush()
        for doc_id, owner in ((10, 1), (11, 1), (20, 2)):
            db.add(Document(id=doc_id, owner_id=owner, original_filename=f"{doc_id}.pdf",
                            stored_filename=f"{doc_id}.pdf", file_path=f"{doc_id}.pdf",
                            extracted_text="Legacy text is not page evidence."))
        db.commit()

    files = {"10.pdf": make_pdf("A chapter on clouds.", PHOTO), "11.pdf": make_pdf(""),
             "20.pdf": make_pdf("Another student's private text.")}
    fetched = []
    calls = []
    state = SimpleNamespace(
        result={"status": "answered", "answer": "  It turns sunlight into chemical energy.  ", "source_ids": [1, 1]},
        before_response=None,
    )

    def download(path):
        fetched.append(path)
        return files[path]

    def generate(**kwargs):
        calls.append(kwargs)
        if state.before_response:
            state.before_response()
        if isinstance(state.result, Exception):
            raise state.result
        return SimpleNamespace(text=json.dumps(state.result))

    def test_db():
        with Session(engine) as db:
            yield db

    def test_user(x_test_user: int = Header(1)):
        return User(id=x_test_user)

    app.dependency_overrides[get_db] = test_db
    app.dependency_overrides[get_current_user] = test_user
    bucket = SimpleNamespace(download=download)
    monkeypatch.setattr("app.domains.documents.service.get_supabase_client",
                        lambda: SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket)))
    monkeypatch.setattr(ai, "get_gemini_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate)))

    limiter.reset()
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, engine=engine, calls=calls, fetched=fetched, state=state)
    limiter.reset()
    engine.dispose()


def ask(tutor, question="What does photosynthesis do?", url=URL):
    return tutor.client.post(url, json={"question": question})


def test_get_is_passive_and_ownership_is_checked_before_pdf_or_model_access(tutor):
    empty = tutor.client.get(URL)
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"document_id": 10, "turns": []}
    assert empty.headers["cache-control"] == "no-store"

    headers = {"X-Test-User": "2"}
    assert tutor.client.get(URL, headers=headers).status_code == 404
    assert tutor.client.post(URL, headers=headers, json={"question": "What is the PDF about?"}).status_code == 404
    assert tutor.client.delete(URL, headers=headers).status_code == 404
    assert not tutor.fetched and not tutor.calls


def test_post_prepares_only_this_pdf_and_persists_server_resolved_sources(tutor):
    response = ask(tutor, "  What does photosynthesis do?  ")
    assert response.status_code == 201, response.text
    turn = response.json()
    assert isinstance(turn["id"], int) and turn["id"] > 0
    assert turn["question"] == "What does photosynthesis do?"
    assert turn["answer"] == "It turns sunlight into chemical energy."
    assert turn["status"] == "answered"
    assert turn["sources"] == [{"page": 2, "quote": "Photosynthesis converts sunlight into chemical energy."}]
    assert tutor.fetched == ["10.pdf"]
    request, = tutor.calls
    assert request["config"].tools is None
    assert request["config"].response_mime_type == "application/json"
    prompt = json.loads(request["contents"])
    assert prompt["excerpts"] == [{"id": 1, **turn["sources"][0]}]
    assert "Legacy text" not in request["contents"]
    assert tutor.client.get(URL).json()["turns"] == [turn]
    assert tutor.client.get("/documents/11/tutor").json()["turns"] == []

    # Follow-ups may retrieve using the earlier question, but the actual PDF need not be re-read.
    second = ask(tutor, "How does it do that?")
    assert second.status_code == 201, second.text
    assert tutor.fetched == ["10.pdf"]
    followup = json.loads(tutor.calls[-1]["contents"])
    assert followup["recent_questions"] == ["What does photosynthesis do?"]
    assert turn["answer"] not in tutor.calls[-1]["contents"]


@pytest.mark.parametrize("question", ["", "   ", "x" * 1001])
def test_invalid_question_never_prepares_pdf(tutor, question):
    assert ask(tutor, question).status_code == 422
    assert not tutor.fetched and not tutor.calls


@pytest.mark.parametrize(("url", "question"), [
    (URL, "Where are the dinosaurs?"),
    ("/documents/11/tutor", "What does the diagram show?"),
])
def test_missing_relevant_text_is_a_saved_outcome_without_provider_call(tutor, url, question):
    response = ask(tutor, question, url)
    assert response.status_code == 201, response.text
    turn = response.json()
    assert turn["status"] == "insufficient_evidence"
    assert turn["answer"] and turn["sources"] == []
    assert tutor.client.get(url).json()["turns"] == [turn]
    assert not tutor.calls


def test_model_can_explicitly_report_insufficient_evidence(tutor):
    tutor.state.result = {"status": "insufficient_evidence", "answer": "", "source_ids": []}
    response = ask(tutor)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "insufficient_evidence"
    assert response.json()["answer"] and response.json()["sources"] == []


def test_gemini_is_measured_as_a_tutor_call(tutor, monkeypatch):
    operations = []

    @contextmanager
    def record_call(operation):
        operations.append(operation)
        yield

    monkeypatch.setattr(ai.settings, "ai_telemetry_enabled", True)
    monkeypatch.setattr(ai, "track_ai_call", record_call)
    assert ask(tutor).status_code == 201
    assert operations == ["tutor"]


@pytest.mark.parametrize(("output", "error_code"), [
    ({"status": "answered", "answer": "Invalid source", "source_ids": [99]}, "tutor_invalid_response"),
    ({"status": "answered", "answer": "Outside knowledge", "source_ids": []}, "tutor_invalid_response"),
    ({"status": "answered", "answer": "Invented", "source_ids": ["1"]}, "tutor_invalid_response"),
    ({"status": "answered", "answer": "x" * 4000, "source_ids": [1]}, "tutor_invalid_response"),
    ({"status": "answered", "answer": "Bad source", "source_ids": [1], "quote": "fabricated"}, "tutor_invalid_response"),
    ({"status": "insufficient_evidence", "answer": "Unsupported answer", "source_ids": []}, "tutor_invalid_response"),
    (RuntimeError("provider exception with private content"), "tutor_provider_error"),
])
def test_invalid_output_and_provider_errors_never_change_the_transcript(tutor, output, error_code):
    first = ask(tutor)
    assert first.status_code == 201, first.text
    tutor.state.result = output
    response = ask(tutor)
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == error_code
    assert "private content" not in response.text
    assert tutor.client.get(URL).json()["turns"] == [first.json()]


def test_retrieval_is_deterministic_and_bounds_excerpts_and_recent_questions(tutor):
    with Session(tutor.engine) as db:
        db.add(StudyIndex(document_id=10, status="ready", page_count=11, reason=None, unreadable_pages=[], pages=[
            {"page": page, "text": "Photosynthesis notes. " + "Plant data here. " * 80}
            for page in range(11, 0, -1)
        ]))
        db.commit()

    for number in range(5):
        result = ask(tutor, f"What is photosynthesis? Question {number} " + "a" * 480)
        assert result.status_code == 201, result.text
    first, *_, latest = [json.loads(call["contents"]) for call in tutor.calls]
    assert not tutor.fetched
    assert first["excerpts"] == latest["excerpts"]
    assert len(latest["excerpts"]) == 6
    assert latest["excerpts"][0]["page"] == 1
    assert all(len(excerpt["quote"]) <= 360 for excerpt in latest["excerpts"])
    assert len(latest["recent_questions"]) == 3
    assert all(len(question) <= 300 for question in latest["recent_questions"])
    assert [f"Question {n}" in q for n, q in zip((1, 2, 3), latest["recent_questions"], strict=True)] == [True] * 3


def test_overview_questions_receive_bounded_passages_from_across_the_pdf():
    from app.domains.tutor.generation import select_excerpts
    from app.domains.tutor.schemas import MAX_EXCERPTS

    pages = [{"page": index, "text": "Photosynthesis transfers solar energy into carbohydrates."}
             for index in range(1, 21)]
    excerpts = select_excerpts(pages, "Summarize this PDF", [])
    assert 2 <= len(excerpts) <= MAX_EXCERPTS
    assert excerpts[0].page == 1 and excerpts[-1].page == 20
    assert select_excerpts(pages, "How do glaciers form?", []) == []


def test_clear_preserves_the_pdf_and_does_not_recycle_turn_ids(tutor):
    first = ask(tutor)
    assert first.status_code == 201, first.text
    assert tutor.client.delete(URL).status_code == 204
    assert tutor.client.get(URL).json()["turns"] == []
    second = ask(tutor)
    assert second.status_code == 201, second.text
    assert second.json()["id"] > first.json()["id"]
    assert tutor.fetched == ["10.pdf"]


def test_delete_pdf_cascades_to_tutor_turns(tutor):
    response = ask(tutor)
    assert response.status_code == 201, response.text

    with Session(tutor.engine) as db:
        db.execute(delete(Document).where(Document.id == 10))
        db.commit()
        assert db.get(TutorTurn, response.json()["id"]) is None


def test_clear_during_generation_does_not_restore_old_context(tutor):
    assert ask(tutor).status_code == 201
    tutor.state.before_response = lambda: tutor.client.delete(URL)
    response = ask(tutor)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "tutor_history_changed"
    assert tutor.client.get(URL).json()["turns"] == []
