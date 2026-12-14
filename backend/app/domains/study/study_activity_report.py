import csv
import io
from datetime import UTC, date, datetime, time, timedelta
from enum import IntEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import literal, select, union_all
from sqlalchemy.orm import Session

from app.core.database import begin_sqlite_transaction
from app.domains.documents.model import Document
from app.domains.quizzes.model import QuizAttempt
from app.domains.quizzes.service import calculate_score_percentage
from app.domains.study.analytics import _attempts, _require_owned_document, _utc
from app.domains.study.model import StudyAttempt, StudyPart, StudyQuiz, StudySection


class ReportWindow(IntEnum):
    week = 7
    month = 30
    quarter = 90


class AttemptCounts(BaseModel):
    initial: int = 0
    retry: int = 0
    document_quiz: int = 0


class ReportDay(AttemptCounts):
    date: date
    newly_missed: int = 0
    resolved: int = 0
    needs_review: int = 0


class WindowReviewProgress(BaseModel):
    opening: int
    newly_missed: int
    resolved: int
    needs_review: int


class StudyActivityReport(BaseModel):
    days: ReportWindow
    timezone: str
    document_id: int | None
    start_date: date
    end_date: date
    attempts: AttemptCounts
    review_progress: WindowReviewProgress
    daily: list[ReportDay]


def _now() -> datetime:
    return datetime.now(UTC)


def _report_scope(
    db: Session, owner_id: int, days: ReportWindow, timezone: str, document_id: int | None,
) -> tuple[ZoneInfo, date, date, datetime, datetime]:
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, "Unknown time zone.") from None
    begin_sqlite_transaction(db)
    _require_owned_document(db, owner_id, document_id)

    end_date = _now().astimezone(zone).date()
    start_date = end_date - timedelta(days=days - 1)
    end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
    start = datetime.combine(start_date, time.min, tzinfo=zone).astimezone(UTC)
    return zone, start_date, end_date, start, end


def read_study_report(
    db: Session, owner_id: int, days: ReportWindow, timezone: str, document_id: int | None,
) -> StudyActivityReport:
    zone, start_date, end_date, start, end = _report_scope(db, owner_id, days, timezone, document_id)
    daily = {day: ReportDay(date=day) for day in (start_date + timedelta(days=i) for i in range(days))}

    guided = _attempts(owner_id, document_id).with_only_columns(
        StudyAttempt.created_at, StudyQuiz.kind, StudyQuiz.part_id, StudyQuiz.questions, StudyAttempt.answers,
    ).where(StudyAttempt.created_at < end).order_by(StudyAttempt.created_at, StudyQuiz.id)

    # Older submissions establish the opening balance. Only changes and
    # submitted attempts inside the selected dates contribute to activity.
    opening = 0
    outstanding = set()
    for stamp, kind, part_id, questions, answers in db.execute(guided).yield_per(100):
        day = daily.get(_utc(stamp).astimezone(zone).date())
        if day is not None:
            setattr(day, kind, getattr(day, kind) + 1)
        for question, selected in zip(questions, answers, strict=True):
            key = (part_id, question["topic_id"])
            correct = selected == question["correct_choice_index"]
            if correct and key in outstanding:
                outstanding.remove(key)
                if day is None:
                    opening -= 1
                else:
                    day.resolved += 1
            elif not correct and key not in outstanding:
                outstanding.add(key)
                if day is None:
                    opening += 1
                else:
                    day.newly_missed += 1

    whole = (
        select(QuizAttempt.created_at)
        .join(Document, QuizAttempt.document_id == Document.id)
        .where(QuizAttempt.user_id == owner_id, Document.owner_id == owner_id,
               QuizAttempt.created_at >= start, QuizAttempt.created_at < end)
    )
    if document_id is not None:
        whole = whole.where(QuizAttempt.document_id == document_id)
    for stamp in db.scalars(whole).yield_per(100):
        day = daily.get(_utc(stamp).astimezone(zone).date())
        if day is not None:
            day.document_quiz += 1

    balance = opening
    for day in daily.values():
        balance += day.newly_missed - day.resolved
        day.needs_review = balance

    return StudyActivityReport(
        days=days, timezone=timezone, document_id=document_id, start_date=start_date, end_date=end_date,
        attempts=AttemptCounts(
            initial=sum(day.initial for day in daily.values()), retry=sum(day.retry for day in daily.values()),
            document_quiz=sum(day.document_quiz for day in daily.values()),
        ),
        review_progress=WindowReviewProgress(
            opening=opening, newly_missed=sum(day.newly_missed for day in daily.values()),
            resolved=sum(day.resolved for day in daily.values()), needs_review=balance,
        ),
        daily=list(daily.values()),
    )


def _safe_cell(value: str | None) -> str:
    value = value or ""
    if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(
        ("=", "+", "-", "@", "\uff1d", "\uff0b", "\uff0d", "\uff20")
    ):
        return "'" + value
    return value


def export_attempts(
    db: Session, owner_id: int, days: ReportWindow, timezone: str, document_id: int | None,
) -> tuple[str, str]:
    zone, start_date, end_date, start, end = _report_scope(db, owner_id, days, timezone, document_id)
    guided = _attempts(owner_id, document_id).with_only_columns(
        StudyAttempt.id.label("attempt_id"), StudyAttempt.created_at.label("submitted_at"), StudyQuiz.kind,
        Document.id.label("document_id"), Document.original_filename.label("document_title"),
        StudySection.id.label("section_id"), StudySection.title.label("section_title"),
        StudyPart.id.label("part_id"), StudyPart.number.label("part_number"),
        StudyAttempt.correct_answers.label("correct_count"), StudyAttempt.total_questions.label("question_count"),
    ).where(StudyAttempt.created_at >= start, StudyAttempt.created_at < end)
    whole = select(
        QuizAttempt.id, QuizAttempt.created_at, literal("document_quiz"), Document.id, Document.original_filename,
        literal(None), literal(None), literal(None), literal(None), QuizAttempt.correct_answers,
        QuizAttempt.total_questions,
    ).join(Document, QuizAttempt.document_id == Document.id).where(
        QuizAttempt.user_id == owner_id, Document.owner_id == owner_id,
        QuizAttempt.created_at >= start, QuizAttempt.created_at < end,
    )
    if document_id is not None:
        whole = whole.where(Document.id == document_id)
    combined = union_all(guided, whole).subquery()
    rows = select(combined).order_by(
        combined.c.submitted_at.desc(), combined.c.kind, combined.c.attempt_id.desc(),
    )

    output = io.StringIO(newline="")
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow([
        "attempt_id", "submitted_at", "timezone", "kind", "document_id", "document_title",
        "section_id", "section_title", "part_id", "part_number", "correct_count", "question_count",
        "score_percentage",
    ])
    for row in db.execute(rows).yield_per(100):
        writer.writerow([
            row.attempt_id, _utc(row.submitted_at).astimezone(zone).isoformat(), timezone, row.kind,
            row.document_id, _safe_cell(row.document_title), row.section_id, _safe_cell(row.section_title),
            row.part_id, row.part_number, row.correct_count, row.question_count,
            calculate_score_percentage(row.correct_count, row.question_count),
        ])
    return f"study-attempts-{start_date}-{end_date}.csv", output.getvalue()
