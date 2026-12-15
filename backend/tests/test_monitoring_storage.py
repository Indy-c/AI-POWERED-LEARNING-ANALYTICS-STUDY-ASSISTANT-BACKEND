from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import UploadFile
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.database import Base, create_database_engine
from app.domains.admin import model
from app.domains.documents import service
from app.domains.documents.model import Document
from app.domains.users import service as accounts
from app.domains.users.model import User


def student():
    return User(id=1, email="test@example.test", full_name="Test Student", hashed_password="unused")


def pdf(name, **values):
    return Document(owner_id=1, original_filename=name, stored_filename=name,
                    file_path=f"users/1/documents/{name}", **values)


@pytest.fixture
def db():
    engine = create_database_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add(student())
            session.commit()
            yield session
    finally:
        engine.dispose()


@pytest.fixture
def reports(db, monkeypatch):
    from app.domains.admin import storage

    monkeypatch.setattr(storage, "SessionLocal", sessionmaker(db.get_bind(), autoflush=False))
    monkeypatch.setattr(storage, "get_supabase_client", lambda: pytest.fail("unexpected provider call"))
    monkeypatch.setattr(settings, "pdf_storage_quota_bytes", None)
    return storage


@pytest.fixture
def bucket(monkeypatch):
    bucket = SimpleNamespace(upload=lambda *args: None, remove=lambda paths: None)
    client = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket))
    monkeypatch.setattr(service, "get_supabase_client", lambda: client)
    monkeypatch.setattr(accounts, "get_supabase_client", lambda: client)
    monkeypatch.setattr(service, "extract_pdf_text_from_bytes", lambda _: "short")
    return bucket


@pytest.mark.anyio
async def test_upload_records_actual_bytes(db, bucket, reports):
    file = UploadFile(filename="lecture.pdf", file=BytesIO(b"%PDF-123456"), size=999)
    row = await service.save_uploaded_document(db, file, db.get(User, 1))
    assert row.file_size_bytes == 11
    assert reports.get_storage(db, 1).history[0].used_bytes == 11


@pytest.mark.anyio
async def test_history_skips_partial_upload_and_tracks_pdf_and_account_deletion(db, bucket, reports):
    db.add(pdf("legacy.pdf"))
    db.commit()
    user = db.get(User, 1)
    legacy_id = db.scalar(sa.select(Document.id))
    file = UploadFile(filename="lecture.pdf", file=BytesIO(b"%PDF-123456"))
    await service.save_uploaded_document(db, file, user)
    assert reports.get_storage(db, 1).history == []
    assert service.delete_user_document(db, legacy_id, user)
    assert reports.get_storage(db, 1).history[0].used_bytes == 11
    accounts.delete_current_user_account(db, user)
    assert reports.get_storage(db, 1).history[0].used_bytes == 0


@pytest.mark.anyio
async def test_missing_snapshot_table_does_not_poison_user_operations(db, bucket, caplog):
    db.execute(sa.text("DROP TABLE storage_snapshots"))
    db.commit()
    user = db.get(User, 1)
    file = UploadFile(filename="private.pdf", file=BytesIO(b"%PDF-123456"))
    row = await service.save_uploaded_document(db, file, user)
    assert row.file_size_bytes == 11
    assert service.delete_user_document(db, row.id, user)
    db.add(pdf("private.pdf", file_size_bytes=50))
    db.commit()
    accounts.delete_current_user_account(db, user)
    assert db.get(User, 1) is None and db.scalar(sa.select(Document.id)) is None
    assert "private" not in caplog.text


def test_read_only_totals_distinguish_empty_partial_and_complete(db, reports, monkeypatch):
    empty = reports.get_storage(db, 7)
    assert empty.file_count == empty.measured_count == empty.used_bytes == 0
    assert empty.average_bytes is empty.quota_bytes is empty.utilization_percent is None
    assert empty.history == []
    a, b = pdf("a.pdf", file_size_bytes=0), pdf("b.pdf")
    db.add_all([a, b])
    db.commit()
    monkeypatch.setattr(settings, "pdf_storage_quota_bytes", 10)
    partial = reports.get_storage(db, 7)
    assert (partial.file_count, partial.measured_count) == (2, 1)
    assert partial.used_bytes is partial.average_bytes is partial.utilization_percent is None
    assert partial.measured_at is None
    b.file_size_bytes = 15
    db.commit()
    db.add(pdf("pending.pdf"))
    complete = reports.get_storage(db, 7)
    assert (complete.file_count, complete.measured_count, complete.used_bytes) == (2, 2, 15)
    assert (complete.average_bytes, complete.quota_bytes, complete.utilization_percent) == (7.5, 10, 150)
    assert complete.measured_at.utcoffset() == timedelta(0)
    assert complete.history == [] and db.new


@pytest.mark.parametrize("argv", [[], ["--a"], ["--backfill"]])
def test_writes_require_explicit_confirmation(db, reports, argv):
    with pytest.raises(SystemExit):
        reports.main(argv)
    assert db.scalar(sa.select(sa.func.count()).select_from(model.StorageSnapshot)) == 0


def test_history_uses_last_real_sample_per_utc_day(db, reports, monkeypatch):
    now = datetime(2026, 12, 15, 0, 1, tzinfo=timezone.utc)
    for ago, size in [(4, 80), (3, 10), (3, 20), (0, 0)]:
        when = now - timedelta(days=ago)
        monkeypatch.setattr(reports, "utc_now", lambda: when)
        db.execute(sa.delete(Document))
        if size:
            db.add(pdf("a.pdf", file_size_bytes=size))
        db.commit()
        assert reports.main(["--apply"]) == 0
    assert reports.get_storage(db, 4).model_dump(mode="json")["history"] == [
        {"date": "2026-12-12", "used_bytes": 20},
        {"date": "2026-12-15", "used_bytes": 0},
    ]


def test_backfill_only_missing_safe_paths_never_publishes_partial_history(
    db, reports, monkeypatch, capsys, caplog,
):
    db.add_all([pdf("known.pdf", file_size_bytes=8), pdf("a.pdf"), pdf("b.pdf"),
                pdf("c.pdf"), pdf("../escape.pdf")])
    db.commit()
    previous_update = db.scalar(sa.select(Document.updated_at).where(Document.stored_filename == "a.pdf"))
    db.rollback()
    paths = []

    def info(path):
        paths.append(path)
        with db.get_bind().connect() as conn:
            assert not conn.connection.driver_connection.in_transaction
        if path.endswith("b.pdf"):
            raise RuntimeError("private token")
        return {"metadata": {"size": True if path.endswith("c.pdf") else 100}}

    bucket = SimpleNamespace(info=info, download=lambda *_: pytest.fail("read content"))
    client = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket))
    assert reports.main(["--apply"]) != 0
    monkeypatch.setattr(reports, "get_supabase_client", lambda: client)
    assert reports.main(["--apply", "--backfill"]) != 0
    assert sorted(paths) == [f"users/1/documents/{name}.pdf" for name in "abc"]
    assert "private" not in capsys.readouterr().out + caplog.text
    assert db.scalar(sa.select(Document.updated_at).where(Document.stored_filename == "a.pdf")) == previous_update
    partial = reports.get_storage(db, 30)
    assert partial.history == [] and partial.measured_count == 2
    db.execute(sa.delete(Document).where(Document.file_size_bytes.is_(None)))
    db.commit()
    assert reports.main(["--apply"]) == 0
    assert reports.get_storage(db, 1).history[0].used_bytes == 108


def test_metadata_cannot_overwrite_a_replaced_document(db, reports, monkeypatch):
    db.add(pdf("old.pdf"))
    db.commit()

    def info(path):
        db.execute(sa.update(Document).values(file_path="users/1/documents/new.pdf"))
        db.commit()
        return {"metadata": {"size": 100}}

    bucket = SimpleNamespace(info=info)
    client = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket))
    monkeypatch.setattr(reports, "get_supabase_client", lambda: client)
    assert reports.main(["--apply", "--backfill"]) != 0
    assert reports.get_storage(db, 7).measured_count == 0


def test_backfill_accepts_supabase_info_size_and_reports_partial_measurements(db, reports, monkeypatch):
    db.add_all([pdf("first.pdf"), pdf("second.pdf"), pdf("invalid.pdf")])
    db.commit()

    def info(path):
        if path.endswith("invalid.pdf"):
            return {"size": -1}
        return {"size": 100} if path.endswith("first.pdf") else {"metadata": {"size": 80}}

    bucket = SimpleNamespace(info=info)
    client = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket))
    monkeypatch.setattr(reports, "get_supabase_client", lambda: client)
    assert reports.main(["--apply", "--backfill"]) == 1
    partial = reports.get_storage(db, 30)
    assert partial.measured_count == 2
    assert partial.measured_bytes == 180
    assert partial.used_bytes is None and partial.utilization_percent is None
    assert partial.history == []


def test_legacy_backfill_only_stats_registered_files_in_upload_folder(db, reports, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    local = tmp_path / "uploads" / "documents"
    local.mkdir(parents=True)
    (local / "old.pdf").write_bytes(b"%PDF-12345")
    (tmp_path / "outside.pdf").write_bytes(b"unrelated")
    for name in ["old.pdf", "missing.pdf", "../../outside.pdf"]:
        row = pdf(name)
        row.file_path = f"uploads/documents/{name}"
        db.add(row)
    db.commit()
    assert reports.main(["--apply", "--backfill"]) == 1
    partial = reports.get_storage(db, 30)
    assert partial.measured_count == 1 and partial.measured_bytes == 10
    assert partial.used_bytes is None


def test_monitoring_migration_round_trip_preserves_old_rows(tmp_path, monkeypatch):
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = sa.URL.create("sqlite", database=str(tmp_path / "monitor.db")).render_as_string()
    monkeypatch.setattr(settings, "database_url", url)
    engine = create_database_engine(url)
    try:
        previous = "c91a7eb2f064"
        command.upgrade(cfg, previous)
        with Session(engine) as session:
            session.add(student())
            session.flush()
            session.add(pdf("legacy.pdf"))
            session.commit()
        before = set(sa.inspect(engine).get_table_names())
        command.upgrade(cfg, "head")
        assert set(sa.inspect(engine).get_table_names()) == before | {"storage_snapshots", "service_health_events"}
        with Session(engine) as session:
            doc = session.scalar(sa.select(Document))
            assert doc.file_size_bytes is None
            doc.file_size_bytes = 5_000_000_000
            session.add(model.StorageSnapshot(used_bytes=doc.file_size_bytes))
            session.add(model.ServiceHealthEvent(service="brevo", succeeded=True, elapsed_ms=12,
                                                 checked_at=datetime.now(timezone.utc)))
            session.commit()
            assert session.get(model.ServiceHealthEvent, "brevo").elapsed_ms == 12
            assert session.scalar(sa.select(model.StorageSnapshot.used_bytes)) == 5_000_000_000
        command.downgrade(cfg, previous)
        assert set(sa.inspect(engine).get_table_names()) == before
        assert "file_size_bytes" not in {c["name"] for c in sa.inspect(engine).get_columns("documents")}
        command.upgrade(cfg, "head")
        with Session(engine) as session:
            assert session.scalar(sa.select(Document.stored_filename)) == "legacy.pdf"
    finally:
        engine.dispose()
