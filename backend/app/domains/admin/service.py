from datetime import date, timedelta
from typing import get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from sqlalchemy import asc, desc, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from app.domains.admin import analytics
from app.domains.admin.model import AdminAction, utc_now
from app.domains.admin.schemas import (
    AccountAction,
    ActionEntry,
    AdminPage,
    AdminStats,
    SortOrder,
    StatsDays,
    Student,
    StudentSort,
    StudentStatus,
)
from app.domains.users.model import User


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, "Unknown time zone.") from None


def list_actions(
    db: Session, search: str, action: AccountAction | None, from_date: date | None, to_date: date | None,
    timezone: str, limit: int, offset: int,
) -> AdminPage[ActionEntry]:
    zone = _zone(timezone)
    if from_date and to_date and from_date > to_date:
        raise HTTPException(422, "The start date must not be after the end date.")

    # Resolve current names only; deleted accounts leave no personal data in the log.
    admin, student = aliased(User), aliased(User)
    query = (
        select(
            AdminAction.id, AdminAction.action, AdminAction.created_at, AdminAction.admin_id,
            admin.full_name.label("admin_name"), AdminAction.target_id.label("student_id"),
            student.full_name.label("student_name"),
        )
        .outerjoin(admin, admin.id == AdminAction.admin_id)
        .outerjoin(student, student.id == AdminAction.target_id)
        .where(AdminAction.action.in_(get_args(AccountAction)))
    )
    if action:
        query = query.where(AdminAction.action == action)
    if search := search.strip():
        matches = [
            admin.full_name.icontains(search, autoescape=True),
            student.full_name.icontains(search, autoescape=True),
        ]
        account_id = search.removeprefix("#")
        if account_id.isascii() and account_id.isdecimal() and int(account_id) <= 2_147_483_647:
            matches.extend([AdminAction.admin_id == int(account_id), AdminAction.target_id == int(account_id)])
        query = query.where(or_(*matches))
    try:
        if from_date:
            query = query.where(AdminAction.created_at >= analytics.midnight(from_date, zone))
        if to_date:
            query = query.where(AdminAction.created_at < analytics.midnight(to_date + timedelta(days=1), zone))
    except OverflowError:
        raise HTTPException(422, "Choose a valid date range.") from None

    rows = db.execute(
        query.order_by(AdminAction.created_at.desc(), AdminAction.id.desc()).limit(limit + 1).offset(offset)
    ).mappings().all()
    return AdminPage[ActionEntry](items=rows[:limit], has_more=len(rows) > limit)


_STUDENT_COLUMNS = (
    User.id, User.email, User.full_name, User.is_active, User.created_at,
    User.hashed_password.is_not(None).label("has_password"),
    User.google_subject.is_not(None).label("google_connected"),
)


def list_students(
    db: Session, search: str, status: StudentStatus | None, limit: int, offset: int,
    sort: StudentSort = "registered", order: SortOrder = "desc",
) -> AdminPage[Student]:
    query = select(*_STUDENT_COLUMNS).where(User.role == "student")
    if status:
        query = query.where(User.is_active.is_(status == "active"))
    if search := search.strip():
        query = query.where(User.full_name.icontains(search, autoescape=True) | User.email.icontains(search, autoescape=True))
    column = {
        "name": func.lower(User.full_name),
        "registered": User.created_at,
        "status": ~User.is_active,  # Alphabetical: active before inactive.
    }[sort]
    direction = asc if order == "asc" else desc
    rows = db.execute(
        query.order_by(direction(column), direction(User.id)).limit(limit + 1).offset(offset)
    ).mappings().all()
    return AdminPage[Student](items=rows[:limit], has_more=len(rows) > limit)


def set_student_status(db: Session, admin_id: int, student_id: int, is_active: bool) -> Student:
    student = db.execute(
        update(User)
        .where(User.id == student_id, User.role == "student", User.is_active != is_active)
        .values(is_active=is_active, session_version=User.session_version + 1)
        .returning(*_STUDENT_COLUMNS)
    ).mappings().one_or_none()
    if student is not None:
        action = "student_reactivated" if is_active else "student_deactivated"
        db.add(AdminAction(admin_id=admin_id, action=action, target_id=student_id))
    else:
        student = db.execute(
            select(*_STUDENT_COLUMNS).where(User.id == student_id, User.role == "student")
        ).mappings().one_or_none()
        if student is None:
            raise HTTPException(404, "Student not found")

    result = Student.model_validate(student)
    db.commit()
    return result


def get_stats(db: Session, timezone: str = "UTC", days: StatsDays = StatsDays.MONTH) -> AdminStats:
    return analytics.get_stats(db, _zone(timezone), utc_now(), days)
