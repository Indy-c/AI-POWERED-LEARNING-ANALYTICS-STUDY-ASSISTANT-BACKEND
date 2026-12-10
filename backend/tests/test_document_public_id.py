from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from app.core.config import settings
from app.domains.documents.model import Document
from .test_study_workflow import pdf_bytes, upload_pdf, workspace  # noqa: F401


def test_document_uuid_and_legacy_id_resolve_same_owned_record(workspace, monkeypatch):
    client, engine = workspace
    content = pdf_bytes()
    document = upload_pdf(client, content)
    public_id = document["public_id"]
    assert UUID(public_id).version == 4
    assert upload_pdf(client, content)["public_id"] != public_id
    assert client.get("/documents").status_code == 200
    assert public_id in {item["public_id"] for item in client.get("/documents").json()}
    assert client.get(f"/documents/{document['id']}").json() == document
    assert client.get(f"/documents/{public_id}").json() == document
    assert client.get(f"/documents/{str(uuid4())}").status_code == 404
    assert client.get("/documents/not-a-document-id").status_code == 422

    other_user = {"X-Test-User": "2"}
    paths = (
        f"/documents/{public_id}",
        f"/documents/{public_id}/file",
        f"/documents/{public_id}/text",
        f"/documents/{public_id}/study",
        f"/ai/documents/{public_id}/study-materials",
    )
    for path in paths:
        assert client.get(path, headers=other_user).status_code == 404
        assert client.get(path).status_code == 200
    assert client.get(paths[1]).content == content

    monkeypatch.setattr("app.domains.roadmap.router.generate_gemini_roadmap", lambda _: [
        {"title": "Review", "description": "Review the notes."},
    ])
    assert client.post(f"/roadmap/documents/{public_id}").json()["document_id"] == document["id"]
    assert client.delete(paths[0], headers=other_user).status_code == 404
    with Session(engine) as db:
        db.get(Document, document["id"]).file_path = None
        db.commit()
    assert client.delete(paths[0]).status_code == 200
    assert client.get(paths[0]).status_code == 404


def test_uuid_backfill_preserves_document_and_study_references(tmp_path, monkeypatch):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = sa.URL.create("sqlite", database=str(tmp_path / "documents.db"))
    monkeypatch.setattr(settings, "database_url", url.render_as_string())
    engine = sa.create_engine(url)
    previous = "f0d11f85a807"
    now = datetime.now(UTC)

    try:
        command.upgrade(config, previous)
        metadata = sa.MetaData()
        users = sa.Table("users", metadata, autoload_with=engine)
        documents = sa.Table("documents", metadata, autoload_with=engine)
        study_indexes = sa.Table("study_indexes", metadata, autoload_with=engine)
        with engine.begin() as connection:
            connection.execute(users.insert().values(
                id=1, email="student@example.com", full_name="Student",
                hashed_password="test-hash", role="student", is_active=True,
            ))
            for doc_id in (7, 8):
                connection.execute(documents.insert().values(
                    id=doc_id, owner_id=1, original_filename="notes.pdf", stored_filename="old.pdf",
                    file_path=f"old/{doc_id}.pdf", processing_status="uploaded",
                    created_at=now, updated_at=now,
                ))
            connection.execute(study_indexes.insert().values(
                document_id=7, status="ready", page_count=1, pages=[], unreadable_pages=[],
            ))

        command.upgrade(config, "head")
        with engine.connect() as connection:
            entries = connection.execute(sa.text(
                "SELECT id, file_path, public_id FROM documents ORDER BY id"
            )).all()
            assert [(row.id, row.file_path) for row in entries] == [(7, "old/7.pdf"), (8, "old/8.pdf")]
            ids = {UUID(row.public_id) for row in entries}
            assert len(ids) == 2 and all(value.version == 4 for value in ids)
            assert connection.scalar(sa.select(study_indexes.c.document_id)) == 7
        with engine.begin() as connection:
            with pytest.raises(sa.exc.IntegrityError):
                connection.execute(sa.text("UPDATE documents SET public_id = NULL WHERE id = 7"))
            with pytest.raises(sa.exc.IntegrityError):
                connection.execute(sa.text(
                    "UPDATE documents SET public_id = (SELECT public_id FROM documents WHERE id = 8) WHERE id = 7"
                ))

        command.downgrade(config, previous)
        assert "public_id" not in {column["name"] for column in sa.inspect(engine).get_columns("documents")}
        with engine.connect() as connection:
            assert connection.scalar(sa.select(study_indexes.c.document_id)) == 7
            assert connection.scalar(sa.select(documents.c.file_path).where(documents.c.id == 7)) == "old/7.pdf"
    finally:
        engine.dispose()


def test_uuid_outline_does_not_attach_source_to_a_replaced_document(workspace, monkeypatch):
    client, engine = workspace
    upload = upload_pdf(client, pdf_bytes())

    def replace_during_pdf_read(_pdf):
        with Session(engine) as db:
            db.delete(db.get(Document, upload["id"]))
            db.flush()
            db.add(Document(id=upload["id"], owner_id=1, original_filename="new.pdf", stored_filename="new.pdf"))
            db.commit()
        return {"status": "no_text", "reason": None, "page_count": 1, "pages": [], "unreadable_pages": [1]}

    monkeypatch.setattr("app.domains.study.service.index_pdf_for_study", replace_during_pdf_read)
    assert client.post(f"/documents/{upload['public_id']}/study/prepare").status_code == 404
    assert client.get(f"/documents/{upload['id']}/study").json()["status"] == "not_prepared"
