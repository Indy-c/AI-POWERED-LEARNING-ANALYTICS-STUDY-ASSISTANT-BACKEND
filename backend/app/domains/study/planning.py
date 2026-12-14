from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import begin_sqlite_transaction, get_db
from app.domains.auth.dependencies import get_current_user
from app.domains.documents.model import Document
from app.domains.study.analytics import _require_owned_document, _utc
from app.domains.study.model import StudyIndex, StudyPart, StudySection
from app.domains.study.service import section_progress
from app.domains.study.study_activity_report import ReportWindow, StudyActivityReport, export_attempts, read_study_report
from app.domains.users.model import User


class PlanAction(BaseModel):
    kind: Literal["resume", "review", "start"]
    reason: str
    document_id: int
    document_title: str
    section_id: int
    section_title: str
    part_id: int | None
    part_number: int | None
    missed_topics: list[str] = Field(default_factory=list)


class StudyPlan(BaseModel):
    actions: list[PlanAction] = Field(max_length=5)


@dataclass
class Candidate:
    action: PlanAction
    start_page: int
    activity_at: datetime
    misses: set[int] = field(default_factory=set)

    def rank(self):
        return (
            {"resume": 0, "review": 1, "start": 2}[self.action.kind],
            -len(self.misses) if self.action.kind == "review" else 0,
            -_utc(self.activity_at).timestamp(), -self.action.document_id,
            self.start_page, self.action.section_id, self.action.part_number or 0,
        )


def read_study_plan(db: Session, owner_id: int, document_id: int | None) -> StudyPlan:
    begin_sqlite_transaction(db)
    _require_owned_document(db, owner_id, document_id)
    query = (
        select(StudySection, Document.original_filename, Document.created_at, StudyIndex.unreadable_pages)
        .join(Document, StudySection.document_id == Document.id)
        .join(StudyIndex, StudySection.document_id == StudyIndex.document_id)
        .where(Document.owner_id == owner_id, StudyIndex.status == "ready")
    )
    if document_id is not None:
        query = query.where(Document.id == document_id)
    sections = [
        (section, title, created_at)
        for section, title, created_at, unreadable in db.execute(query)
        if not set(range(section.start_page, section.end_page + 1)).issubset(unreadable)
    ]
    progress = section_progress(db, [section.id for section, *_ in sections])
    candidates = []
    document_activity = {}
    for section, title, created_at in sections:
        document_activity.setdefault(section.document_id, _utc(created_at))
        parts = progress[section.id]
        refs = dict(document_id=section.document_id, document_title=title,
                    section_id=section.id, section_title=section.title)
        next_part = None
        for part in parts:
            if part.activity_at is not None:
                document_activity[section.document_id] = max(document_activity[section.document_id], _utc(part.activity_at))
            misses = part.missed
            if part.pending or misses:
                reason = "You started this quiz but have not submitted it." if part.pending else (
                    "You missed this concept in practice." if len(misses) == 1
                    else f"You missed {len(misses)} concepts in practice."
                )
                action = PlanAction(kind="resume" if part.pending else "review", reason=reason,
                                    part_id=part.part.id, part_number=part.part.number, **refs)
                candidates.append(Candidate(action, section.start_page, part.activity_at or created_at, misses))
            elif part.state != "practiced" and next_part is None:
                next_part = part

        if not parts or next_part is not None:
            action = PlanAction(
                kind="start", reason="This section still has material to study.",
                part_id=next_part.part.id if next_part else None,
                part_number=next_part.part.number if next_part else None, **refs,
            )
            candidates.append(Candidate(action, section.start_page, created_at))

    for candidate in candidates:
        if candidate.action.kind == "start":
            candidate.activity_at = document_activity[candidate.action.document_id]
    ranked = sorted(candidates, key=Candidate.rank)[:5]
    review_parts = [item.action.part_id for item in ranked if item.misses]
    lessons = dict(db.execute(
        select(StudyPart.id, StudyPart.lesson).where(StudyPart.id.in_(review_parts))
    ).tuples().all()) if review_parts else {}
    for item in ranked:
        lesson = lessons.get(item.action.part_id) or {}
        item.action.missed_topics = [
            objective["title"] for objective in lesson.get("objectives", ()) if objective["id"] in item.misses
        ]
    return StudyPlan(actions=[item.action for item in ranked])


router = APIRouter(tags=["Study planning and reporting"])


@router.get("/study/plan", response_model=StudyPlan)
def get_study_plan(
    document_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    return read_study_plan(db, user.id, document_id)


@router.get("/analytics/study/report", response_model=StudyActivityReport)
def get_study_report(
    days: ReportWindow = Query(ReportWindow.month),
    timezone: str = Query("UTC", max_length=64),
    document_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    return read_study_report(db, user.id, days, timezone, document_id)


@router.get("/analytics/study/report/export", response_class=Response)
def get_study_report_export(
    days: ReportWindow = Query(ReportWindow.month),
    timezone: str = Query("UTC", max_length=64),
    document_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    filename, content = export_attempts(db, user.id, days, timezone, document_id)
    return Response(content, media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
    })
