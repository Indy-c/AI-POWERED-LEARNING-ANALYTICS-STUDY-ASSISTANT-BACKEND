from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.domains.admin import health, service, storage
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


router = APIRouter(prefix="/admin", tags=["Admin"], dependencies=[Depends(_no_store), Depends(require_admin)])
DB = Annotated[Session, Depends(get_db)]
CurrentAdmin = Annotated[User, Depends(require_admin)]
ResourceId = Annotated[int, Path(gt=0, le=2_147_483_647)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=2_147_483_647)]
Search = Annotated[str, Query(max_length=255)]
TimeZone = Annotated[str, Query(max_length=64)]


@router.get("/stats")
def get_stats(db: DB, timezone: TimeZone = "UTC", days: StatsDays = StatsDays.MONTH) -> AdminStats:
    return service.get_stats(db, timezone, days)


@router.get("/health")
def get_health(db: DB) -> health.HealthReport:
    return health.get_health(db)


@router.get("/storage")
def get_storage(db: DB, days: StatsDays = StatsDays.MONTH) -> storage.StorageReport:
    return storage.get_storage(db, days)


@router.get("/students")
def get_students(
    db: DB, q: Search = "", status: StudentStatus | None = None, limit: Limit = 20, offset: Offset = 0,
    sort: StudentSort = "registered", order: SortOrder = "desc",
) -> AdminPage[Student]:
    return service.list_students(db, q, status, limit, offset, sort, order)


@router.patch("/students/{student_id}/status")
def update_student(student_id: ResourceId, data: StudentStatusChange, db: DB, operator: CurrentAdmin) -> Student:
    return service.set_student_status(db, operator.id, student_id, data.is_active)


@router.get("/actions")
def get_actions(
    db: DB, q: Search = "", action: AccountAction | None = None,
    from_date: date | None = None, to_date: date | None = None,
    timezone: TimeZone = "UTC", limit: Limit = 20, offset: Offset = 0,
) -> AdminPage[ActionEntry]:
    return service.list_actions(db, q, action, from_date, to_date, timezone, limit, offset)
