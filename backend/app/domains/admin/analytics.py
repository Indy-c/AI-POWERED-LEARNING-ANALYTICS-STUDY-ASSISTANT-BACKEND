from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from typing import get_args
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, literal, select, union_all
from sqlalchemy.orm import Session

from app.domains.admin.model import AICall
from app.domains.admin.schemas import ActivityDay, AdminStats, AIDay, AIOperationMetrics, AIStats
from app.domains.admin.telemetry import AIOperation
from app.domains.documents.model import Document
from app.domains.quizzes.model import QuizAttempt
from app.domains.study.model import StudyAttempt, StudyPart, StudyQuiz, StudySection
from app.domains.users.model import User


def midnight(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)


class _Window:
    def __init__(self, zone: ZoneInfo, now: datetime, days: int):
        self.zone = zone
        self.now = now
        first = now.astimezone(zone).date() - timedelta(days=days - 1)
        self.dates = [first + timedelta(days=i) for i in range(days)]
        self.start = midnight(first, zone)

    def includes(self, column):
        return column.between(self.start, self.now)

    def local_day(self, db: Session, column):
        if db.get_bind().dialect.name == "postgresql":
            return func.date(func.timezone(self.zone.key, column)).label("local_day")
        # SQLite has no IANA zones. Compare UTC instants with each local midnight,
        # including on days that span 23 or 25 hours.
        return case(
            *((column < midnight(day, self.zone), previous) for previous, day in zip(self.dates, self.dates[1:])),
            else_=self.dates[-1],
        ).label("local_day")


def _student_attempts():
    document = (
        select(QuizAttempt.user_id, QuizAttempt.created_at, literal(False).label("guided"))
        .join(Document, Document.id == QuizAttempt.document_id)
        .where(Document.owner_id == QuizAttempt.user_id)
    )
    guided = (
        select(Document.owner_id, StudyAttempt.created_at, literal(True))
        .select_from(StudyAttempt)
        .join(StudyQuiz, StudyQuiz.id == StudyAttempt.quiz_id)
        .join(StudyPart, StudyPart.id == StudyQuiz.part_id)
        .join(StudySection, StudySection.id == StudyPart.section_id)
        .join(Document, Document.id == StudySection.document_id)
    )
    submissions = union_all(document, guided).subquery()
    return (
        select(submissions)
        .join(User, User.id == submissions.c.user_id)
        .where(User.role == "student")
        .subquery()
    )


def _ai_stats(db: Session, window: _Window) -> AIStats:
    daily = {day: AIDay(date=day) for day in window.dates}
    calls, failures, elapsed = Counter(), Counter(), Counter()
    rows = db.execute(
        select(
            window.local_day(db, AICall.created_at), AICall.operation, func.count(),
            func.count(case((AICall.succeeded.is_(False), 1))), func.sum(AICall.elapsed_ms),
        )
        .where(window.includes(AICall.created_at), AICall.operation.in_(get_args(AIOperation)))
        .group_by("local_day", AICall.operation)
    )
    for day, operation, count, failed, duration in rows:
        daily[day].calls += count
        daily[day].failures += failed
        calls[operation] += count
        failures[operation] += failed
        elapsed[operation] += duration

    total = calls.total()
    return AIStats(
        window_days=len(daily), daily=list(daily.values()), calls=total, failures=failures.total(),
        average_latency_ms=round(elapsed.total() / total, 1) if total else None,
        operations=[
            AIOperationMetrics(
                operation=op, calls=calls[op], failures=failures[op],
                average_latency_ms=round(elapsed[op] / calls[op], 1),
            )
            for op in sorted(calls)
        ],
    )


def get_stats(db: Session, zone: ZoneInfo, now: datetime, days: int) -> AdminStats:
    window = _Window(zone, now, days)
    students = select(func.count()).select_from(User).where(User.role == "student")
    documents = (
        select(func.count()).select_from(Document)
        .join(User, User.id == Document.owner_id).where(User.role == "student")
    )
    student_count, active_count = db.execute(
        students.add_columns(func.count(case((User.is_active.is_(True), 1))))
    ).one()
    daily = {day: ActivityDay(date=day) for day in window.dates}

    def counts(query, column):
        return db.execute(
            query.add_columns(window.local_day(db, column)).where(window.includes(column)).group_by("local_day")
        )

    for count, day in counts(students, User.created_at):
        daily[day].registrations = count
    for count, day in counts(documents, Document.created_at):
        daily[day].uploads = count

    attempts = _student_attempts().c
    in_window = window.includes(attempts.created_at)
    total, learners = db.execute(select(
        func.count(), func.count(func.distinct(case((in_window, attempts.user_id)))),
    )).one()
    rows = db.execute(
        select(
            window.local_day(db, attempts.created_at), func.count(), func.count(func.distinct(attempts.user_id)),
            func.count(case((attempts.guided, 1))),
        )
        .where(in_window)
        .group_by("local_day")
    )
    for day, count, active, guided in rows:
        daily[day].attempts = count
        daily[day].active_learners = active
        daily[day].guided_attempts = guided
        daily[day].document_attempts = count - guided

    return AdminStats(
        students=student_count, active_students=active_count, active_learners=learners,
        documents=db.scalar(documents), quiz_attempts=total, daily_activity=list(daily.values()),
        ai=_ai_stats(db, window),
    )
