"""Operator-only preview and execution for a disposable hosted environment."""

import argparse
import hashlib
import hmac
import json
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.domains.auth.model import EmailAction, GoogleOAuthFlow
from app.domains.documents.model import Document
from app.domains.flashcards.model import Flashcard
from app.domains.quizzes.model import QuizAttempt
from app.domains.study import model as study_models
from app.domains.users.model import User
from app.domains.users.service import delete_current_user_account


def preview_reset(db: Session, project_ref: str, bucket: str) -> dict:
    users = db.execute(select(User.id, User.email, User.role).order_by(User.id)).all()
    docs = db.execute(select(Document.id, Document.owner_id, Document.file_path).order_by(Document.id)).all()
    paths = {row.file_path for row in docs if row.file_path}
    unsafe = [row.id for row in docs if row.file_path and (
        not row.file_path.startswith(f"users/{row.owner_id}/documents/")
        or ".." in PurePosixPath(row.file_path).parts or "\\" in row.file_path
    )]
    summary = {
        "project_ref": project_ref,
        "bucket": bucket,
        "accounts": len(users),
        "account_ids": [row.id for row in users],
        "documents": len(docs),
        "objects": len(paths),
        "unscoped_document_ids": unsafe,
        "flashcards": db.scalar(select(func.count()).select_from(Flashcard)),
        "document_attempts": db.scalar(select(func.count()).select_from(QuizAttempt)),
        "guided_attempts": db.scalar(select(func.count()).select_from(study_models.StudyAttempt)),
        "email_actions": db.scalar(select(func.count()).select_from(EmailAction)),
        "oauth_actions": db.scalar(select(func.count()).select_from(GoogleOAuthFlow)),
    }
    fingerprint = json.dumps([summary, [list(row) for row in users], [list(row) for row in docs]], sort_keys=True)
    return {**summary, "confirmation": hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()}


def apply_reset(db: Session, preview: dict, confirmation: str, backup_reference: str) -> None:
    if not backup_reference.strip():
        raise ValueError("A verified database and PDF backup reference is required.")
    current = preview_reset(db, preview["project_ref"], preview["bucket"])
    if not hmac.compare_digest(confirmation, current["confirmation"]):
        raise ValueError("The preview does not match. Generate and approve a fresh preview.")
    if current["unscoped_document_ids"]:
        raise ValueError("Some document paths are not scoped to their owners. Reconcile them before resetting.")
    for user_id in current["account_ids"]:
        user = db.get(User, user_id)
        if user is None:
            raise ValueError("The accounts changed during maintenance. Stop and verify the environment.")
        delete_current_user_account(db, user)
    db.execute(delete(EmailAction))
    db.execute(delete(GoogleOAuthFlow))
    db.commit()


def matches_reset_project(database_url: str, storage_url: str, project_ref: str) -> bool:
    if not project_ref.isascii() or not project_ref.replace("-", "").isalnum():
        return False
    database = make_url(database_url)
    storage = urlsplit(storage_url)
    return (
        database.get_backend_name() == "postgresql"
        and database.database == "postgres"
        and storage.scheme == "https"
        and storage.netloc == f"{project_ref}.supabase.co"
        and (
            database.host == f"db.{project_ref}.supabase.co"
            or (
                (database.host or "").endswith(".pooler.supabase.com")
                and database.username == f"postgres.{project_ref}"
            )
        )
    )


def reset_target_digest(project_ref: str, bucket: str) -> str:
    target = json.dumps([project_ref, bucket], separators=(",", ":"))
    return hashlib.sha256(target.encode("utf-8")).hexdigest()


def approved_maintenance_target() -> str | None:
    project, bucket = settings.account_reset_project_ref, settings.account_reset_bucket
    if (settings.account_reset_maintenance and project and bucket
            and bucket == settings.supabase_storage_bucket
            and matches_reset_project(settings.database_url, settings.supabase_url or "", project)):
        return reset_target_digest(project, bucket)
    return None


def verify_deployed_maintenance(origin: str, project_ref: str, bucket: str) -> bool:
    try:
        target = urlsplit(origin)
        if (target.scheme != "https" or not (target.hostname or "").endswith(".onrender.com")
                or target.netloc != target.hostname or target.path not in ("", "/")
                or target.query or target.fragment):
            return False
        response = httpx.get(origin.rstrip("/") + "/healthz", timeout=8, follow_redirects=False)
        response.raise_for_status()
        status = response.json()
    except (ValueError, httpx.HTTPError):
        return False
    return isinstance(status, dict) and status.get("account_reset_target") == reset_target_digest(project_ref, bucket)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-ref", required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--backup-reference", default="")
    args = parser.parse_args()
    if (not matches_reset_project(settings.database_url, settings.supabase_url or "", args.project_ref)
            or args.bucket != settings.supabase_storage_bucket):
        parser.error("The configured database and storage do not match the named project and bucket.")
    if args.execute and (
        approved_maintenance_target() != reset_target_digest(args.project_ref, args.bucket)
        or not verify_deployed_maintenance(settings.account_reset_api_origin or "", args.project_ref, args.bucket)
    ):
        parser.error("The allowlisted target must be in maintenance on the deployed API before reset.")
    with SessionLocal() as db:
        preview = preview_reset(db, args.project_ref, args.bucket)
        print(json.dumps(preview, indent=2))
        if args.execute:
            try:
                apply_reset(db, preview, args.confirm, args.backup_reference)
            except ValueError as exc:
                parser.error(str(exc))
            print(json.dumps(preview_reset(db, args.project_ref, args.bucket), indent=2))


if __name__ == "__main__":
    main()
