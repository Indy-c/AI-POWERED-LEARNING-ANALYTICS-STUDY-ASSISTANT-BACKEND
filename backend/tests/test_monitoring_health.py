from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa
from pydantic import SecretStr
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import Base, create_database_engine
from app.domains.admin.model import AICall
from app.domains.auth import email_delivery
from app.domains.documents import service as documents
from app.domains.documents.model import Document
from app.domains.users import service as accounts
from app.domains.users.model import User


NOW = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def providers(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected provider request")

    monkeypatch.setattr(httpx, "post", unexpected)
    monkeypatch.setattr(documents, "get_supabase_client", unexpected)
    monkeypatch.setattr(accounts, "get_supabase_client", unexpected)
    monkeypatch.setattr(settings, "supabase_url", "https://private.invalid")
    monkeypatch.setattr(settings, "supabase_service_role_key", "private")
    monkeypatch.setattr(settings, "gemini_api_key", "private")
    monkeypatch.setattr(settings, "ai_telemetry_enabled", True)
    monkeypatch.setattr(settings, "password_email_enabled", True)
    monkeypatch.setattr(settings, "email_frontend_origin", "https://private.invalid")
    monkeypatch.setattr(settings, "email_sender", "private@example.test")
    monkeypatch.setattr(settings, "brevo_api_key", SecretStr("private"))


@pytest.fixture
def db():
    engine = create_database_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


@pytest.fixture
def health(monkeypatch):
    from app.domains.admin import health

    monkeypatch.setattr(health, "_event_engine", None, raising=False)
    monkeypatch.setattr(health, "_latest", {})
    monkeypatch.setattr(health, "utc_now", lambda: NOW)
    return health


def services(health, db):
    report = health.get_health(db)
    assert isinstance(report, health.HealthReport)
    assert "private" not in report.model_dump_json()
    return {row.key: row for row in report.services}


def test_persistent_evidence_is_bounded_sanitized_and_shared(db, health, monkeypatch):
    # Explicitly inject a disposable sink; no real provider or application DB.
    monkeypatch.setattr(health, "_event_engine", db.get_bind())
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: SimpleNamespace(raise_for_status=lambda: None))
    email_delivery.send_action("private@example.test", "reset", "private")
    with health.observe_request("storage", bind=db.get_bind()):
        pass
    later = NOW + timedelta(minutes=1)
    monkeypatch.setattr(health, "utc_now", lambda: later)
    with pytest.raises(ValueError, match="original"), health.observe_request("storage", bind=db.get_bind()):
        raise ValueError("original private")
    # An older completion arriving late must not overwrite newer evidence.
    monkeypatch.setattr(health, "utc_now", lambda: NOW)
    with health.observe_request("storage", bind=db.get_bind()):
        pass
    monkeypatch.setattr(health, "utc_now", lambda: later)
    health._latest.clear()
    rows = services(health, db)
    assert rows["storage"].status == "degraded" and rows["storage"].checked_at == later
    assert rows["brevo"].status == "healthy" and rows["brevo"].checked_at == NOW
    assert "this worker" not in rows["brevo"].detail
    table = Base.metadata.tables["service_health_events"]
    assert set(table.c.keys()) == {"service", "succeeded", "elapsed_ms", "checked_at"}
    assert db.scalars(sa.select(table.c.service).order_by(table.c.service)).all() == ["brevo", "storage"]


def test_sink_failure_keeps_newer_local_observation_and_original_exception(db, health, monkeypatch, caplog):
    monkeypatch.setattr(health, "_event_engine", db.get_bind())
    with health.observe_request("storage", bind=db.get_bind()):
        pass
    assert db.scalar(sa.text("SELECT count(*) FROM service_health_events")) == 1
    db.rollback()

    def broken(*_):
        raise RuntimeError("private sink failure")

    sa.event.listen(db.get_bind(), "begin", broken)
    monkeypatch.setattr(health, "utc_now", lambda: NOW + timedelta(seconds=1))
    try:
        with pytest.raises(ValueError, match="original"), health.observe_request("storage", bind=db.get_bind()):
            raise ValueError("original")
    finally:
        sa.event.remove(db.get_bind(), "begin", broken)
    assert services(health, db)["storage"].status == "degraded"
    assert "private" not in caplog.text


def test_storage_does_not_use_an_unrelated_sink(db, health, monkeypatch):
    other = create_database_engine("sqlite://")
    try:
        sa.event.listen(other, "connect", lambda *_: pytest.fail("unrelated DB opened"))
        monkeypatch.setattr(health, "_event_engine", other)
        with health.observe_request("storage", bind=db.get_bind()):
            pass
        assert services(health, db)["storage"].status == "healthy"
    finally:
        other.dispose()


def test_no_probes_or_autoflush_and_disabled_config_is_not_an_outage(db, health, monkeypatch):
    db.add(AICall(operation="summary", succeeded=True, elapsed_ms=1))
    rows = services(health, db)
    assert list(rows) == ["api", "database", "storage", "gemini", "brevo"]
    assert rows["api"].status == rows["database"].status == "healthy"
    assert rows["api"].checked_at == rows["database"].checked_at == NOW
    for key in ("storage", "gemini", "brevo"):
        assert rows[key].checked_at is None and rows[key].status == "unknown"
    monkeypatch.setattr(settings, "supabase_url", None)
    monkeypatch.setattr(settings, "password_email_enabled", False)
    monkeypatch.setattr(settings, "ai_telemetry_enabled", False)
    disabled = services(health, db)
    for key in ("storage", "gemini", "brevo"):
        assert disabled[key].status == "unknown" and disabled[key].detail != rows[key].detail
    assert db.new


def test_gemini_uses_latest_attempt_and_stale_is_unknown(db, health):
    def attempt(age, success, ms):
        db.add(AICall(operation="private", succeeded=success, elapsed_ms=ms, created_at=NOW - age))
        db.commit()
        return services(health, db)["gemini"]

    stale = attempt(timedelta(days=2), True, 8)
    assert stale.status == "unknown" and stale.checked_at == NOW - timedelta(days=2)
    failed = attempt(timedelta(minutes=1), False, 10)
    assert failed.status == "degraded" and failed.checked_at == NOW - timedelta(minutes=1)
    recent = attempt(timedelta(minutes=1), True, 217)
    assert recent.status == "healthy" and "217 ms" in recent.detail


def test_failed_telemetry_query_preserves_caller_transaction(db, health):
    db.execute(sa.text("DROP TABLE ai_calls"))
    db.add(User(full_name="Example", email="person@example.test", hashed_password="test"))
    db.flush()
    rows = services(health, db)
    assert rows["database"].status == "healthy" and rows["gemini"].status == "unknown"
    assert db.scalar(sa.select(sa.func.count(User.id))) == 1
    db.rollback()
    assert db.scalar(sa.select(sa.func.count(User.id))) == 0


def test_db_failure_is_safe_and_does_not_claim_gemini_failure(db, health, monkeypatch):
    def unavailable(*args, **kwargs):
        raise sa.exc.OperationalError("private", {}, RuntimeError("private"))

    monkeypatch.setattr(db, "connection", unavailable)
    rows = services(health, db)
    assert rows["database"].status == "unavailable"
    assert rows["gemini"].status == "unknown"


def test_storage_upload_observed(db, health, monkeypatch):
    bucket = SimpleNamespace(upload=lambda *args: None)
    client = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket))
    monkeypatch.setattr(documents, "extract_pdf_text_from_bytes", lambda _: "text")
    monkeypatch.setattr(documents, "get_supabase_client", lambda: client)
    documents._prepare_uploaded_pdf("private", b"pdf", "application/pdf")
    assert services(health, db)["storage"].status == "healthy"


def test_storage_failure_and_recovery_then_stale(db, health, monkeypatch):
    def fail(*args):
        raise RuntimeError("private")

    bucket = SimpleNamespace(download=fail)
    client = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket))
    monkeypatch.setattr(documents, "get_supabase_client", lambda: client)
    doc = Document(file_path="private")
    with pytest.raises(RuntimeError, match="private"):
        documents.download_document_bytes(doc)
    assert services(health, db)["storage"].status == "degraded"
    bucket.download = lambda _: b"pdf"
    assert documents.download_document_bytes(doc) == b"pdf"
    last = services(health, db)["storage"]
    assert last.status == "healthy" and last.checked_at == NOW and "ms" in last.detail
    monkeypatch.setattr(health, "utc_now", lambda: NOW + timedelta(days=2))
    stale = services(health, db)["storage"]
    assert stale.status == "unknown" and stale.checked_at == NOW


@pytest.mark.parametrize("delete_account", [True, False])
def test_delete_observed_without_second_db_writer(db, health, monkeypatch, delete_account):
    client = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: SimpleNamespace(remove=lambda paths: None)))
    monkeypatch.setattr(accounts if delete_account else documents, "get_supabase_client", lambda: client)
    user = User(id=1, full_name="Example", email="person@example.test", hashed_password="test")
    db.add(user)
    db.flush()
    db.add(Document(id=1, owner_id=1, file_path="private", original_filename="a.pdf", stored_filename="a.pdf"))
    db.commit()
    if delete_account:
        accounts.delete_current_user_account(db, user)
    else:
        assert documents.delete_user_document(db, 1, user)
    assert db.get(Document, 1) is None
    assert services(health, db)["storage"].status == "healthy"


@pytest.mark.parametrize("code, expected", [(201, "healthy"), (401, "degraded"), (None, "degraded")])
def test_brevo_records_only_attempt_outcome(db, health, monkeypatch, caplog, code, expected):
    def post(*args, **kwargs):
        if code is None:
            raise httpx.ConnectError("private")
        return httpx.Response(code, text="private", request=httpx.Request("POST", "https://private.invalid"))

    monkeypatch.setattr(httpx, "post", post)
    email_delivery.send_action("private@example.test", "reset", "private")
    last = services(health, db)["brevo"]
    assert last.status == expected and last.checked_at == NOW and "ms" in last.detail
    assert "private" not in caplog.text and "private" not in repr(health._latest)
    monkeypatch.setattr(settings, "password_email_enabled", False)
    assert services(health, db)["brevo"].status == "unknown"


@pytest.mark.parametrize("clock", ["perf_counter", "utc_now"])
def test_observation_failure_never_changes_provider_results(health, monkeypatch, caplog, clock):
    def broken():
        raise RuntimeError("private")

    monkeypatch.setattr(health, clock, broken)
    with health.observe_request("storage"):
        pass
    bucket = SimpleNamespace(download=lambda _: b"pdf")
    client = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket))
    monkeypatch.setattr(documents, "get_supabase_client", lambda: client)
    doc = Document(file_path="private")
    assert documents.download_document_bytes(doc) == b"pdf"
    bucket.download = lambda _: (_ for _ in ()).throw(ValueError("original"))
    with pytest.raises(ValueError, match="original"):
        documents.download_document_bytes(doc)
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: SimpleNamespace(raise_for_status=lambda: None))
    email_delivery.send_action("private@example.test", "reset", "private")
    assert "private" not in caplog.text
