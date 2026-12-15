from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import begin_sqlite_transaction
from app.core.storage import get_supabase_client
from app.core.security import hash_password

from app.domains.admin.health import observe_request
from app.domains.admin.storage import snapshot_after_commit
from app.domains.users.model import User
from app.domains.users.schemas import UserCreate
from app.domains.documents.model import Document
from app.domains.documents.service import ensure_owned_document_references
from app.domains.flashcards.model import Flashcard
from app.domains.quizzes.model import QuizAttempt

# Get a user by email, ignoring case
def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(
        select(User).where(func.lower(User.email) == func.lower(email))
    )

# Create and save a new user
def create_user(db: Session, user_data: UserCreate, *, verified_at: datetime | None = None) -> User:
    db_user = User(
        email=user_data.email,
        full_name=user_data.full_name,
        hashed_password=hash_password(user_data.password),
        email_verified_at=verified_at,
    )
    db.add(db_user)
    db.commit()
    db.refresh(db_user)

    return db_user


def update_profile_name(db: Session, user: User, name: str) -> User:
    if user.full_name != name:
        user.full_name = name
        db.commit()
        db.refresh(user)
    return user

# Delete the current user and all owned data
def delete_current_user_account(db: Session, current_user: User) -> None:
    begin_sqlite_transaction(db, write=True)
    documents = (
        db.query(Document)
        .filter(Document.owner_id == current_user.id)
        .all()
    )
    ensure_owned_document_references(db, [document.id for document in documents], current_user.id)

    file_paths = [
        document.file_path
        for document in documents
        if document.file_path
    ]
    
    if file_paths:
        supabase = get_supabase_client()
        with observe_request("storage", bind=db.get_bind()):
            supabase.storage.from_(settings.supabase_storage_bucket).remove(file_paths)
    
    db.query(Flashcard).filter(Flashcard.user_id == current_user.id).delete()
    db.query(QuizAttempt).filter(QuizAttempt.user_id == current_user.id).delete()
    db.query(Document).filter(Document.owner_id == current_user.id).delete()

    db.delete(current_user)
    db.commit()
    if documents:
        snapshot_after_commit(db)

def update_user_password(
    db: Session,
    user_id: int,
    expected_version: int,
    new_password: str,
) -> int | None:
    next_version = expected_version + 1
    result = db.execute(
        update(User)
        .where(User.id == user_id, User.session_version == expected_version)
        .values(
            hashed_password=hash_password(new_password),
            session_version=next_version,
        )
    )
    if result.rowcount != 1:
        db.rollback()
        return None

    db.commit()
    return next_version
