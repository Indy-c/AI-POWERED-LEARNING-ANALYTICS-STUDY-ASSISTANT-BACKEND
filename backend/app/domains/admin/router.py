from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.domains.admin import service
from app.domains.admin.schemas import (
    AdminPage,
    AdminReport,
    AdminStats,
    ReportCreate,
    ReportDecision,
    ReportStatus,
    Student,
    StudentReport,
    StudentStatusChange,
)
from app.domains.auth.dependencies import get_current_user
from app.domains.users.model import User


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


def require_admin(user: Annotated[User, Depends(get_current_user)]) -> User:
    if user.role != "admin" or not user.is_active:
        raise HTTPException(403, "Administrator access required.")
    return user


def require_student(user: Annotated[User, Depends(get_current_user)]) -> User:
    if user.role != "student" or not user.is_active:
        raise HTTPException(403, "Student access required.")
    return user


router = APIRouter(dependencies=[Depends(_no_store)])
reports = APIRouter(prefix="/reports", tags=["Reports"])
admin = APIRouter(prefix="/admin", tags=["Admin"], dependencies=[Depends(require_admin)])

DB = Annotated[Session, Depends(get_db)]
CurrentAdmin = Annotated[User, Depends(require_admin)]
CurrentStudent = Annotated[User, Depends(require_student)]
ResourceId = Annotated[int, Path(gt=0, le=2_147_483_647)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=2_147_483_647)]


@reports.post("", status_code=201)
def create_report(data: ReportCreate, db: DB, student: CurrentStudent) -> StudentReport:
    return service.create_report(db, student.id, data)


@reports.get("/me")
def my_reports(db: DB, student: CurrentStudent, limit: Limit = 20) -> list[StudentReport]:
    return service.list_student_reports(db, student.id, limit)


@admin.get("/stats")
def get_stats(db: DB) -> AdminStats:
    return service.get_stats(db)


@admin.get("/students")
def get_students(db: DB, q: Annotated[str, Query(max_length=255)] = "", limit: Limit = 20, offset: Offset = 0) -> AdminPage[Student]:
    return service.list_students(db, q, limit, offset)


@admin.patch("/students/{student_id}/status")
def update_student(student_id: ResourceId, data: StudentStatusChange, db: DB, operator: CurrentAdmin) -> Student:
    return service.set_student_status(db, operator.id, student_id, data.is_active)


@admin.get("/reports")
def get_reports(
    db: DB, status: ReportStatus | None = None, limit: Limit = 20, offset: Offset = 0,
) -> AdminPage[AdminReport]:
    return service.list_reports(db, status, limit, offset)


@admin.patch("/reports/{report_id}")
def update_report(report_id: ResourceId, data: ReportDecision, db: DB, operator: CurrentAdmin) -> AdminReport:
    return service.decide_report(db, operator.id, report_id, data)


router.include_router(reports)
router.include_router(admin)
