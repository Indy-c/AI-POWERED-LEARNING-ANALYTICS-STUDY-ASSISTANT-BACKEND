"""Passive service health: no provider probes, credentials or request content."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Lock
from time import perf_counter
from typing import Iterator, Literal

from pydantic import BaseModel
from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import engine
from app.domains.admin.model import AICall, ServiceHealthEvent, utc_now


class ServiceHealth(BaseModel):
    key: Literal["api", "database", "storage", "gemini", "brevo"]
    status: Literal["healthy", "degraded", "unavailable", "unknown"]
    checked_at: datetime | None
    detail: str


class HealthReport(BaseModel):
    services: list[ServiceHealth]


@dataclass(frozen=True)
class _Observation:
    succeeded: bool
    elapsed_ms: int
    checked_at: datetime


# SQLite storage deletes already own the writer. Only PostgreSQL gets a separate sink.
_event_engine = engine if engine.dialect.name == "postgresql" else None
_Provider = Literal["storage", "brevo"]
_latest: dict[_Provider, _Observation] = {}
_lock = Lock()
_MAX_AGE = timedelta(hours=24)


def _persist(key: _Provider, event: _Observation, bind: Engine | Connection | None) -> None:
    # Brevo runs in a background task without a request session. Storage must
    # belong to this application engine, not an overridden or detached session.
    if _event_engine is None or (key == "storage" and bind is not _event_engine):
        return
    table = ServiceHealthEvent.__table__
    values = dict(succeeded=event.succeeded, elapsed_ms=event.elapsed_ms, checked_at=event.checked_at)
    statement = insert(table).values(service=key, **values)
    with _event_engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql("SET LOCAL statement_timeout = '1s'")
        connection.execute(statement.on_conflict_do_update(
            index_elements=[table.c.service], set_=values,
            where=table.c.checked_at <= statement.excluded.checked_at,
        ))


@contextmanager
def observe_request(key: _Provider, *, bind: Engine | Connection | None = None) -> Iterator[None]:
    try:
        started = perf_counter()
    except Exception:
        yield
        return
    succeeded = False
    try:
        yield
        succeeded = True
    finally:
        try:
            elapsed = round((perf_counter() - started) * 1000)
            event = _Observation(succeeded, elapsed, utc_now())
            with _lock:
                if key not in _latest or _latest[key].checked_at <= event.checked_at:
                    _latest[key] = event
            _persist(key, event, bind)
        except Exception:
            # Telemetry must never replace the actual return value or exception.
            pass


def _provider(key: Literal["storage", "gemini", "brevo"], now: datetime,
              observation: _Observation | None, reason: str | None = None) -> ServiceHealth:
    if reason or observation is None:
        detail = reason or ("No recorded request." if key == "gemini" else "No request observed on this worker.")
        return ServiceHealth(key=key, status="unknown", checked_at=None, detail=detail)

    stamp = observation.checked_at
    if not timedelta(0) <= now - stamp <= _MAX_AGE:
        return ServiceHealth(key=key, status="unknown", checked_at=stamp, detail="No recent request (24h).")
    outcome = "succeeded" if observation.succeeded else "failed"
    return ServiceHealth(
        key=key, status="healthy" if observation.succeeded else "degraded", checked_at=stamp,
        detail=f"Last observed request {outcome} ({observation.elapsed_ms} ms).",
    )


def _database(db: Session) -> ServiceHealth:
    started = perf_counter()
    try:
        # Connection savepoints avoid Session.begin_nested()'s unconditional flush.
        connection = db.connection()
        with connection.begin_nested():
            connection.execute(select(1)).scalar_one()
    except SQLAlchemyError:
        return ServiceHealth(key="database", status="unavailable", checked_at=utc_now(),
                             detail="Database check failed.")
    elapsed = round((perf_counter() - started) * 1000)
    return ServiceHealth(key="database", status="healthy", checked_at=utc_now(),
                         detail=f"Database query succeeded ({elapsed} ms).")


def _utc(stamp: datetime) -> datetime:
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _observations(db: Session, available: bool) -> dict[_Provider, _Observation]:
    with _lock:
        latest = _latest.copy()
    if available:
        try:
            connection = db.connection()
            with connection.begin_nested():
                rows = connection.execute(select(ServiceHealthEvent.__table__)).all()
            for row in rows:
                stamp = _utc(row.checked_at)
                if row.service not in latest or latest[row.service].checked_at <= stamp:
                    latest[row.service] = _Observation(row.succeeded, row.elapsed_ms, stamp)
        except SQLAlchemyError:
            # Keep local evidence if the table is not available yet.
            pass
    return latest


def _gemini(db: Session, available: bool) -> ServiceHealth:
    reason = None
    observation = None
    if not settings.gemini_api_key:
        reason = "Gemini is not configured."
    elif not settings.ai_telemetry_enabled:
        reason = "AI telemetry is disabled."
    elif not available:
        reason = "AI telemetry unavailable."
    else:
        try:
            connection = db.connection()
            with connection.begin_nested():
                row = connection.execute(
                    select(AICall.succeeded, AICall.elapsed_ms, AICall.created_at)
                    .order_by(AICall.created_at.desc(), AICall.id.desc()).limit(1)
                ).first()
            if row:
                observation = _Observation(row.succeeded, row.elapsed_ms, _utc(row.created_at))
        except SQLAlchemyError:
            reason = "AI telemetry unavailable."
    return _provider("gemini", utc_now(), observation, reason)


def get_health(db: Session) -> HealthReport:
    from app.domains.auth.email_delivery import can_send

    database = _database(db)
    gemini = _gemini(db, database.status == "healthy")
    storage_ready = all((settings.supabase_url, settings.supabase_service_role_key, settings.supabase_storage_bucket))
    latest = _observations(db, database.status == "healthy")
    now = utc_now()
    return HealthReport(services=[
        ServiceHealth(key="api", status="healthy", checked_at=now, detail="API request handled."),
        database,
        _provider("storage", now, latest.get("storage"), None if storage_ready else "Storage is not configured."),
        gemini,
        _provider("brevo", now, latest.get("brevo"), None if can_send() else "Email is disabled or not configured."),
    ])
