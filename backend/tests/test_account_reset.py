from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import Base, create_database_engine
from app.domains.auth.email_actions import issue_action
from app.domains.auth.model import EmailAction, GoogleOAuthFlow
from app.domains.documents.model import Document
from app.domains.users.model import User
from app.domains.users import service as user_service
from app.shared.account_reset import apply_reset, matches_reset_project, preview_reset, reset_target_digest, verify_deployed_maintenance


def test_hosted_reset_requires_live_maintenance_for_the_same_target(monkeypatch):
    origin = "https://study-preview.onrender.com"
    digest = reset_target_digest("demo-reference", "documents")
    readings = iter([{"status": "healthy"}, {"account_reset_target": digest}])

    def get(url, *, timeout, follow_redirects):
        assert (url, timeout, follow_redirects) == (origin + "/healthz", 8, False)
        return httpx.Response(200, json=next(readings), request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    assert not verify_deployed_maintenance(origin, "demo-reference", "documents")
    assert verify_deployed_maintenance(origin, "demo-reference", "documents")
    assert not verify_deployed_maintenance("http://127.0.0.1", "demo-reference", "documents")


def test_reset_requires_the_exact_supabase_database_and_storage_hosts():
    url = "postgresql+psycopg://postgres.demo-reference:secret@aws-1.pooler.supabase.com:5432/postgres"
    storage = "https://demo-reference.supabase.co"
    assert matches_reset_project(url, storage, "demo-reference")
    assert matches_reset_project(
        "postgresql+psycopg://postgres:secret@db.demo-reference.supabase.co:5432/postgres",
        storage, "demo-reference",
    )
    assert not matches_reset_project(url.replace("aws-1.pooler.supabase.com", "localhost"),
                                     storage, "demo-reference")
    assert not matches_reset_project(url, "http://demo-reference.supabase.co", "demo-reference")
    assert not matches_reset_project(url, "https://other-reference.supabase.co", "demo-reference")


def test_reset_requires_current_preview_and_backup_before_removing_accounts(monkeypatch, tmp_path: Path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'disposable.db'}")
    Base.metadata.create_all(engine)
    removed = []

    class Bucket:
        def remove(self, paths):
            removed.extend(paths)

    class Storage:
        def from_(self, _name):
            return Bucket()

    class FakeSupabase:
        storage = Storage()

    monkeypatch.setattr(user_service, "get_supabase_client", FakeSupabase)
    with Session(engine) as db:
        existing = User(email="old@study-pilot-demo.org", full_name="Old", hashed_password="unused")
        db.add(existing)
        db.flush()
        uid = existing.id
        db.add(Document(owner_id=uid, original_filename="course.pdf", stored_filename="file.pdf",
                        file_path=f"users/{uid}/documents/file.pdf"))
        db.add(GoogleOAuthFlow(state_hash="old", nonce_hash="old", browser_challenge="a" * 43,
                              intent="sign_in", expires_at=datetime.now(UTC) + timedelta(minutes=1)))
        db.commit()
        issue_action(db, "next@study-pilot-demo.org", "register", resend_key="A" * 43)
        preview = preview_reset(db, "demo-reference", "documents")
        assert preview["accounts"] == 1 and preview["objects"] == 1
        assert preview["email_actions"] == 1 and preview["oauth_actions"] == 1

        with pytest.raises(ValueError, match="backup"):
            apply_reset(db, preview, preview["confirmation"], "")
        with pytest.raises(ValueError, match="preview"):
            apply_reset(db, preview, "old confirmation", "verified local test backup")
        assert removed == []
        apply_reset(db, preview, preview["confirmation"], "verified local test backup")
        assert len(removed) == 1
        for model in (User, Document, EmailAction, GoogleOAuthFlow):
            assert db.scalar(select(func.count()).select_from(model)) == 0
    engine.dispose()
