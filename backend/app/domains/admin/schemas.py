from datetime import datetime, timezone
from typing import Annotated, Generic, Literal, Self, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_validator

Category = Literal["incorrect_answer", "incorrect_source", "inappropriate_content", "document_issue", "other"]
EvidenceChoice = Literal["answer", "source"]
Decision = Literal["reviewed", "dismissed"]
ReportStatus = Literal["pending", "reviewed", "dismissed"]
RecordId = Annotated[int, Field(strict=True, gt=0, le=2_147_483_647)]


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


UtcDateTime = Annotated[datetime, AfterValidator(_as_utc)]


class WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReportCreate(WriteModel):
    document_id: RecordId
    tutor_turn_id: RecordId | None = None
    category: Category
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    evidence_choice: EvidenceChoice | None = None
    evidence_index: Annotated[int, Field(strict=True, ge=0)] | None = None

    @model_validator(mode="after")
    def validate_evidence_selection(self) -> Self:
        if self.evidence_choice and self.tutor_turn_id is None:
            raise ValueError("A tutor turn is required to share evidence.")
        if (self.evidence_choice == "source") != (self.evidence_index is not None):
            raise ValueError("Provide an evidence index only when sharing a source quote.")
        return self


class ReportDecision(WriteModel):
    status: Decision
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class StudentStatusChange(WriteModel):
    is_active: StrictBool


class ReadModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class StudentReport(ReadModel):
    id: int
    document_id: int
    category: Category
    status: ReportStatus
    created_at: UtcDateTime
    decided_at: UtcDateTime | None


class AdminReport(ReadModel):
    id: int
    reporter_id: int
    category: Category
    note: str
    evidence_choice: EvidenceChoice | None
    evidence_text: str | None
    evidence_page: int | None
    status: ReportStatus
    decision_reason: str | None
    created_at: UtcDateTime
    decided_at: UtcDateTime | None


class Student(ReadModel):
    id: int
    email: str
    full_name: str
    is_active: bool
    created_at: UtcDateTime


Item = TypeVar("Item")


class AdminPage(BaseModel, Generic[Item]):
    items: list[Item]
    has_more: bool


class AIMetrics(BaseModel):
    calls: int
    failures: int
    average_latency_ms: float | None


class AIOperationMetrics(AIMetrics):
    operation: str


class AIStats(AIMetrics):
    window_days: int
    operations: list[AIOperationMetrics]


class AdminStats(BaseModel):
    students: int
    active_students: int
    documents: int
    reports: int
    pending_reports: int
    ai: AIStats
