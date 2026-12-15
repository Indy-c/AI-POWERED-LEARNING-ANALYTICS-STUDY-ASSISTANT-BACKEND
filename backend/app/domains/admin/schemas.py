from datetime import date, datetime, timezone
from enum import IntEnum
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, StrictBool

AccountAction = Literal["student_deactivated", "student_reactivated"]
StudentStatus = Literal["active", "inactive"]
StudentSort = Literal["name", "registered", "status"]
SortOrder = Literal["asc", "desc"]


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


UtcDateTime = Annotated[datetime, AfterValidator(_as_utc)]


class WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StudentStatusChange(WriteModel):
    is_active: StrictBool


class ReadModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ActionEntry(BaseModel):
    id: int
    admin_id: int | None
    admin_name: str | None
    student_id: int
    student_name: str | None
    action: AccountAction
    created_at: UtcDateTime


class Student(ReadModel):
    id: int
    email: str
    full_name: str
    is_active: bool
    created_at: UtcDateTime
    has_password: bool
    google_connected: bool


Item = TypeVar("Item")


class AdminPage(BaseModel, Generic[Item]):
    items: list[Item]
    has_more: bool


class StatsDays(IntEnum):
    WEEK = 7
    MONTH = 30
    QUARTER = 90


class AIMetrics(BaseModel):
    calls: int
    failures: int
    average_latency_ms: float | None


class AIOperationMetrics(AIMetrics):
    operation: str


class AIDay(BaseModel):
    date: date
    calls: int = 0
    failures: int = 0


class AIStats(AIMetrics):
    window_days: int
    operations: list[AIOperationMetrics]
    daily: list[AIDay]


class ActivityDay(BaseModel):
    date: date
    registrations: int = 0
    uploads: int = 0
    attempts: int = 0
    active_learners: int = 0
    guided_attempts: int = 0
    document_attempts: int = 0


class AdminStats(BaseModel):
    students: int
    active_students: int
    active_learners: int
    documents: int
    quiz_attempts: int
    daily_activity: list[ActivityDay]
    ai: AIStats
