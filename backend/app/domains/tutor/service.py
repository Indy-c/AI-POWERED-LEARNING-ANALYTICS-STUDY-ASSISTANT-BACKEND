from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.database import begin_sqlite_transaction
from app.domains.ai_generation.service import GeminiNotConfigured
from app.domains.documents.model import Document
from app.domains.study.model import StudyIndex
from app.domains.study.schemas import SourceRef
from app.domains.study.service import prepare_outline
from app.domains.tutor import generation
from app.domains.tutor.model import TutorTurn
from app.domains.tutor.schemas import TutorHistory, TutorTurnRead

_INSUFFICIENT_ANSWER = "I couldn't find enough evidence in this PDF to answer that question."


def _owned_document(db: Session, document_id: int, owner_id: int, *, lock: bool = False) -> Document:
    begin_sqlite_transaction(db, write=lock)
    query = select(Document).where(Document.id == document_id, Document.owner_id == owner_id)
    if lock and db.get_bind().dialect.name != "sqlite":
        query = query.with_for_update()
    document = db.scalar(query)
    if document is None:
        raise HTTPException(404, "Document not found.")
    return document


def _turns(document_id: int):
    return select(TutorTurn).where(TutorTurn.document_id == document_id)


def _recent_questions(db: Session, document_id: int):
    return db.execute(
        select(TutorTurn.id, TutorTurn.question).where(TutorTurn.document_id == document_id)
        .order_by(TutorTurn.id.desc()).limit(generation.RECENT_QUESTION_LIMIT)
    ).all()


def read_history(db: Session, document_id: int, owner_id: int) -> TutorHistory:
    _owned_document(db, document_id, owner_id)
    turns = db.scalars(_turns(document_id).order_by(TutorTurn.id))
    return TutorHistory(document_id=document_id, turns=[TutorTurnRead.model_validate(turn) for turn in turns])


def _answer(
    question: str, recent_questions: list[str], excerpts: list[SourceRef]
) -> tuple[str, list[SourceRef]] | None:
    try:
        return generation.answer_question(question, recent_questions, excerpts)
    except GeminiNotConfigured:
        raise HTTPException(503, detail={
            "code": "tutor_unavailable", "message": "AI Tutor is not available right now.",
        }) from None
    except generation.TutorProviderError:
        raise HTTPException(502, detail={
            "code": "tutor_provider_error", "message": "AI Tutor could not respond. Try again shortly.",
        }) from None
    except generation.TutorInvalidResponse:
        raise HTTPException(502, detail={
            "code": "tutor_invalid_response", "message": "We could not verify this answer. Try asking again.",
        }) from None


def ask(db: Session, document_id: int, owner_id: int, question: str) -> TutorTurnRead:
    stored_filename = _owned_document(db, document_id, owner_id).stored_filename
    index = db.get(StudyIndex, document_id)
    if index is None:
        prepare_outline(db, document_id, owner_id)
        index = db.get(StudyIndex, document_id)
    if index is None or index.status not in {"ready", "no_text"}:
        raise HTTPException(422, detail={
            "code": "tutor_pdf_unsupported",
            "message": (index and index.reason) or "This PDF could not be indexed.",
        })

    pages = index.pages
    recent = _recent_questions(db, document_id)
    questions = [item.question[:generation.RECENT_QUESTION_LENGTH] for item in reversed(recent)]
    latest_id = recent[0].id if recent else None
    # Do not keep a database transaction or a document lock open for the provider call.
    db.rollback()

    excerpts = generation.select_excerpts(pages, question, questions)
    result = _answer(question, questions, excerpts) if excerpts else None
    document = _owned_document(db, document_id, owner_id, lock=True)
    if document.stored_filename != stored_filename:
        raise HTTPException(404, "Document not found.")
    current_id = db.scalar(
        select(TutorTurn.id).where(TutorTurn.document_id == document_id).order_by(TutorTurn.id.desc()).limit(1)
    )
    if current_id != latest_id:
        raise HTTPException(409, detail={
            "code": "tutor_history_changed", "message": "This conversation changed. Review it and send again.",
        })
    answer, sources = result if result is not None else (_INSUFFICIENT_ANSWER, [])
    turn = TutorTurn(
        document_id=document_id,
        question=question,
        answer=answer,
        sources=[source.model_dump() for source in sources],
    )
    db.add(turn)
    db.flush()
    response = TutorTurnRead.model_validate(turn)
    db.commit()
    return response


def clear_history(db: Session, document_id: int, owner_id: int) -> None:
    _owned_document(db, document_id, owner_id, lock=True)
    db.execute(delete(TutorTurn).where(TutorTurn.document_id == document_id))
    db.commit()
