from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.domains.study.schemas import SourceRef

MAX_QUESTION_LENGTH = 1000
MAX_ANSWER_LENGTH = 3999
MAX_EXCERPTS = 6
TutorStatus = Literal["answered", "insufficient_evidence"]


class TutorQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1,
                                               max_length=MAX_QUESTION_LENGTH)]


class TutorDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    status: TutorStatus
    answer: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_ANSWER_LENGTH)]
    source_ids: list[Annotated[int, Field(ge=1)]] = Field(max_length=MAX_EXCERPTS)


class TutorTurnRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: int
    question: str
    answer: str
    status: TutorStatus
    sources: list[SourceRef]
    created_at: AwareDatetime

    @field_validator("created_at", mode="before")
    @classmethod
    def restore_sqlite_timezone(cls, value):
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class TutorHistory(BaseModel):
    document_id: int
    turns: list[TutorTurnRead]
