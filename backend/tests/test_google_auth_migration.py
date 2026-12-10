from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app.core.config import settings


def test_google_auth_migration_preserves_existing_user(tmp_path, monkeypatch):
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    url = sa.URL.create("sqlite", database=str(tmp_path / "google-auth.db"))
    monkeypatch.setattr(settings, "database_url", url.render_as_string())
    engine = sa.create_engine(url)

    try:
        command.upgrade(config, "45dd620b033a")
        with engine.begin() as connection:
            connection.execute(sa.text("""
                INSERT INTO users (email, full_name, hashed_password, is_active, role)
                VALUES ('student@example.com', 'Test Student', 'test-hash', true, 'student')
            """))

        command.upgrade(config, "head")

        columns = {column["name"]: column for column in sa.inspect(engine).get_columns("users")}
        assert "google_subject" in columns
        assert columns["hashed_password"]["nullable"]
        with engine.connect() as connection:
            assert connection.scalar(sa.text("SELECT hashed_password FROM users")) == "test-hash"

        command.downgrade(config, "45dd620b033a")

        columns = {column["name"]: column for column in sa.inspect(engine).get_columns("users")}
        assert "google_subject" not in columns
        assert not columns["hashed_password"]["nullable"]

        with engine.connect() as connection:
            assert connection.scalar(sa.text("SELECT hashed_password FROM users")) == "test-hash"
    finally:
        engine.dispose()

def test_google_oauth_flow_table_migration_round_trip(tmp_path, monkeypatch):
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    url = sa.URL.create("sqlite", database=str(tmp_path / "google-oauth-flow.db"))
    monkeypatch.setattr(settings, "database_url", url.render_as_string())
    engine = sa.create_engine(url)

    try:
        command.upgrade(config, "04bc0c55ce91")
        assert not sa.inspect(engine).has_table("google_oauth_flows")

        command.upgrade(config, "head")
        inspector = sa.inspect(engine)
        assert inspector.has_table("google_oauth_flows")

        foreign_keys = inspector.get_foreign_keys("google_oauth_flows")
        assert any(
            key["constrained_columns"] == ["user_id"]
            and key["referred_table"] == "users"
            and key["options"].get("ondelete") == "CASCADE"
            for key in foreign_keys
        )

        command.downgrade(config, "04bc0c55ce91")
        assert not sa.inspect(engine).has_table("google_oauth_flows")
    finally:
        engine.dispose()