"""Logical PDF storage. Run python -m app.domains.admin.storage --help locally."""

import argparse
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.storage import get_supabase_client
from app.domains.admin.model import StorageSnapshot, utc_now
from app.domains.documents.model import Document


class StoragePoint(BaseModel):
    date: date
    used_bytes: int


class StorageReport(BaseModel):
    file_count: int
    measured_count: int
    measured_bytes: int
    used_bytes: int | None
    average_bytes: float | None
    quota_bytes: int | None
    utilization_percent: float | None
    measured_at: datetime | None
    history: list[StoragePoint]


def _totals(db: Session) -> tuple[int, int, int]:
    size = Document.file_size_bytes
    count, measured, total = db.execute(
        select(func.count(Document.id), func.count(size), func.sum(size))
    ).one()
    return count, measured, int(total or 0)


def _snapshot(db: Session) -> tuple[int, int, int | None]:
    count, measured, total = _totals(db)
    if count == measured:
        db.add(StorageSnapshot(measured_at=utc_now(), used_bytes=total))
    return count, measured, total if count == measured else None


def snapshot_after_commit(db: Session) -> None:
    """Sample committed state on the caller's database, never on a global fallback."""
    try:
        with Session(db.get_bind(), join_transaction_mode="create_savepoint") as sink, sink.begin():
            _snapshot(sink)
    except Exception:
        # The user's change already committed; a missing sample is a history gap.
        pass


def get_storage(db: Session, days: int) -> StorageReport:
    """Live registered PDF totals plus the last complete observation per UTC day."""
    if days < 1:
        raise ValueError("days must be positive")
    with db.no_autoflush:
        count, measured, measured_bytes = _totals(db)
        total = measured_bytes if count == measured else None
        now = utc_now()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
        snapshot = StorageSnapshot
        rows = db.execute(
            select(snapshot.measured_at, snapshot.used_bytes)
            .where(snapshot.measured_at.between(start, now))
            .order_by(snapshot.measured_at, snapshot.id)
        )
        daily = {}
        for stamp, size in rows:
            # SQLite returns naive UTC, PostgreSQL can use the session time zone.
            day = stamp.astimezone(timezone.utc).date() if stamp.tzinfo else stamp.date()
            daily[day] = size

    quota = settings.pdf_storage_quota_bytes
    return StorageReport(
        file_count=count, measured_count=measured, measured_bytes=measured_bytes, used_bytes=total,
        average_bytes=total / count if total is not None and count else None,
        quota_bytes=quota,
        utilization_percent=100 * total / quota if total is not None and quota else None,
        measured_at=now if total is not None else None,
        history=[StoragePoint(date=day, used_bytes=size) for day, size in daily.items()],
    )


def _local_size(path: str, filename: str) -> int | None:
    if path != f"uploads/documents/{filename}" or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.pdf", filename):
        return None
    file = Path(path)
    try:
        if file.resolve(strict=True) == file.absolute() and file.is_file():
            return file.stat().st_size
    except (OSError, RuntimeError):
        pass
    return None


def _backfill() -> None:
    # Never hold a database transaction or connection while waiting on storage.
    with SessionLocal() as db:
        missing = db.execute(
            select(Document.id, Document.owner_id, Document.file_path, Document.stored_filename)
            .where(Document.file_size_bytes.is_(None), Document.file_path.is_not(None))
        ).all()
    if not missing:
        return

    bucket = None
    updates = []
    for doc_id, owner_id, path, filename in missing:
        if re.fullmatch(rf"users/{owner_id}/documents/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.pdf", path):
            try:
                if bucket is None:
                    bucket = get_supabase_client().storage.from_(settings.supabase_storage_bucket)
                info = bucket.info(path)
                size = info["size"] if "size" in info else info["metadata"]["size"]
            except Exception:
                # Missing objects, malformed responses and provider errors stay unknown.
                continue
        else:
            size = _local_size(path, filename)
        if type(size) is int and 0 <= size <= 2**63 - 1:
            updates.append((doc_id, path, size))

    with SessionLocal.begin() as db:
        for doc_id, path, size in updates:
            db.execute(
                update(Document.__table__)
                .where(Document.id == doc_id, Document.file_path == path, Document.file_size_bytes.is_(None))
                .values(file_size_bytes=size, updated_at=Document.updated_at)
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Record a complete PDF snapshot in the configured database.", allow_abbrev=False,
    )
    parser.add_argument("--apply", required=True, action="store_true", help="Confirm database writes.")
    parser.add_argument("--backfill", action="store_true", help="Read missing sizes from Supabase or local file metadata.")
    args = parser.parse_args(argv)
    try:
        if args.backfill:
            _backfill()
        with SessionLocal.begin() as db:
            count, measured, total = _snapshot(db)
            if total is None:
                print(f"Measured {measured}/{count} PDFs. No snapshot recorded.")
                return 1
    except Exception:
        print("Storage measurement failed. Check database and storage configuration.")
        return 1
    print(f"Snapshot recorded: {count} PDFs, {total} bytes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
