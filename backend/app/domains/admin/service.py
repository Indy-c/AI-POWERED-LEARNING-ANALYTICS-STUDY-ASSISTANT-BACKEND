from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session, load_only

from app.core.database import begin_sqlite_transaction
from app.domains.admin.model import AICall, AdminAction, ContentReport, utc_now
from app.domains.admin.schemas import (
    AIOperationMetrics,
    AIStats,
    AdminPage,
    AdminReport,
    AdminStats,
    ReportCreate,
    ReportDecision,
    ReportStatus,
    Student,
    StudentReport,
)
from app.domains.documents.model import Document
from app.domains.tutor.model import TutorTurn
from app.domains.users.model import User

AI_WINDOW_DAYS = 30


def _report_evidence(db: Session, data: ReportCreate) -> tuple[str | None, int | None]:
    if data.tutor_turn_id is None:
        return None, None

    selected = {"answer": TutorTurn.answer, "source": TutorTurn.sources}.get(data.evidence_choice)
    columns = (TutorTurn.id,) if selected is None else (TutorTurn.id, selected)
    turn = db.execute(
        select(*columns)
        .where(TutorTurn.id == data.tutor_turn_id, TutorTurn.document_id == data.document_id)
        .with_for_update(read=True, key_share=True)
    ).one_or_none()
    if turn is None:
        raise HTTPException(404, "Tutor turn not found")

    if data.evidence_choice == "answer":
        if isinstance(turn[1], str) and turn[1].strip():
            return turn[1], None
    elif data.evidence_choice == "source":
        sources, index = turn[1], data.evidence_index
        if isinstance(sources, list) and index is not None and index < len(sources):
            source = sources[index]
            if isinstance(source, dict):
                quote, page = source.get("quote"), source.get("page")
                if isinstance(quote, str) and quote.strip() and type(page) is int and 0 < page <= 2_147_483_647:
                    return quote, page
    else:
        return None, None
    raise HTTPException(422, "The selected evidence is unavailable.")


def create_report(db: Session, user_id: int, data: ReportCreate) -> StudentReport:
    begin_sqlite_transaction(db, write=True)
    owned = db.scalar(
        select(Document.id)
        .where(Document.id == data.document_id, Document.owner_id == user_id)
        .with_for_update(read=True, key_share=True)
    )
    if owned is None:
        raise HTTPException(404, "Document not found")

    evidence_text, evidence_page = _report_evidence(db, data)
    report = ContentReport(
        reporter_id=user_id,
        document_id=data.document_id,
        tutor_turn_id=data.tutor_turn_id,
        category=data.category,
        note=data.note,
        evidence_choice=data.evidence_choice,
        evidence_text=evidence_text,
        evidence_page=evidence_page,
    )
    db.add(report)
    db.flush()
    result = StudentReport.model_validate(report)
    db.commit()
    return result


def list_student_reports(db: Session, user_id: int, limit: int) -> list[StudentReport]:
    rows = db.scalars(
        select(ContentReport)
        .options(load_only(
            ContentReport.id, ContentReport.document_id, ContentReport.category,
            ContentReport.status, ContentReport.created_at, ContentReport.decided_at,
            raiseload=True,
        ))
        .where(ContentReport.reporter_id == user_id)
        .order_by(ContentReport.id.desc())
        .limit(limit)
    )
    return [StudentReport.model_validate(row) for row in rows]


def list_reports(db: Session, status: ReportStatus | None, limit: int, offset: int) -> AdminPage[AdminReport]:
    query = select(ContentReport)
    if status is not None:
        query = query.where(ContentReport.status == status)
    rows = db.scalars(query.order_by(ContentReport.id.desc()).limit(limit + 1).offset(offset)).all()
    return AdminPage[AdminReport](items=rows[:limit], has_more=len(rows) > limit)


def decide_report(db: Session, admin_id: int, report_id: int, data: ReportDecision) -> AdminReport:
    report = db.scalar(
        update(ContentReport)
        .where(ContentReport.id == report_id, ContentReport.status == "pending")
        .values(status=data.status, decision_reason=data.reason, decided_at=utc_now())
        .returning(ContentReport)
    )
    if report is None:
        if db.scalar(select(ContentReport.id).where(ContentReport.id == report_id)) is None:
            raise HTTPException(404, "Report not found")
        raise HTTPException(409, "This report has already been decided.")

    db.add(AdminAction(admin_id=admin_id, action=f"report_{data.status}", target_id=report_id))
    result = AdminReport.model_validate(report)
    db.commit()
    return result


def list_students(db: Session, search: str, limit: int, offset: int) -> AdminPage[Student]:
    query = select(User).options(load_only(User.id, User.full_name, User.email, User.is_active, User.created_at))
    query = query.where(User.role == "student")
    if search := search.strip():
        query = query.where(User.full_name.icontains(search, autoescape=True) | User.email.icontains(search, autoescape=True))
    rows = db.scalars(query.order_by(User.id.desc()).limit(limit + 1).offset(offset)).all()
    return AdminPage[Student](items=rows[:limit], has_more=len(rows) > limit)


def set_student_status(db: Session, admin_id: int, student_id: int, is_active: bool) -> Student:
    student = db.scalar(
        update(User)
        .where(User.id == student_id, User.role == "student", User.is_active != is_active)
        .values(is_active=is_active, session_version=User.session_version + 1)
        .returning(User)
    )
    if student is not None:
        action = "student_reactivated" if is_active else "student_deactivated"
        db.add(AdminAction(admin_id=admin_id, action=action, target_id=student_id))
    else:
        student = db.scalar(select(User).where(User.id == student_id, User.role == "student"))
        if student is None:
            raise HTTPException(404, "Student not found")

    result = Student.model_validate(student)
    db.commit()
    return result


def get_stats(db: Session) -> AdminStats:
    student_count, active_count = db.execute(
        select(func.count(), func.count(case((User.is_active.is_(True), 1))))
        .select_from(User)
        .where(User.role == "student")
    ).one()
    report_count, pending_count = db.execute(
        select(func.count(), func.count(case((ContentReport.status == "pending", 1)))).select_from(ContentReport)
    ).one()
    document_count = db.scalar(select(func.count()).select_from(Document))
    cutoff = utc_now() - timedelta(days=AI_WINDOW_DAYS)
    rows = db.execute(
        select(
            AICall.operation, func.count(), func.count(case((AICall.succeeded.is_(False), 1))),
            func.sum(AICall.elapsed_ms),
        )
        .where(AICall.created_at >= cutoff)
        .group_by(AICall.operation)
        .order_by(AICall.operation)
    ).all()

    total_calls = sum(calls for _, calls, _, _ in rows)
    return AdminStats(
        students=student_count, active_students=active_count, documents=document_count,
        reports=report_count, pending_reports=pending_count,
        ai=AIStats(
            window_days=AI_WINDOW_DAYS,
            calls=total_calls,
            failures=sum(failures for _, _, failures, _ in rows),
            average_latency_ms=round(sum(elapsed for _, _, _, elapsed in rows) / total_calls, 1) if total_calls else None,
            operations=[
                AIOperationMetrics(
                    operation=operation, calls=calls, failures=failures, average_latency_ms=round(elapsed / calls, 1),
                )
                for operation, calls, failures, elapsed in rows
            ],
        ),
    )
