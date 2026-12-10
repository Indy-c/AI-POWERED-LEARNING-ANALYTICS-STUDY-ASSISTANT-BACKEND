import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domains.users.model import User
from app.domains.users.service import get_user_by_email


def test_google_only_user_can_be_saved_without_a_password():
    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)

    with Session(engine) as db:
        user = User(
            email="google-student@example.com",
            full_name="Google Student",
            hashed_password=None,
            google_subject="google-test-user-123",
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        assert user.hashed_password is None
        assert user.google_subject == "google-test-user-123"

def test_user_requires_at_least_one_sign_in_method():
    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)

    with Session(engine) as db:
        db.add(User(
            email="no-login@example.com",
            full_name="No Login",
            hashed_password=None,
            google_subject=None,
        ))

        with pytest.raises(IntegrityError):
            db.commit()

def test_user_email_is_unique_regardless_of_case():
    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)

    with Session(engine) as db:
        db.add(User(
            email="Student@example.com",
            full_name="First Student",
            hashed_password="test-hash",
        ))
        db.commit()

        db.add(User(
            email="student@example.com",
            full_name="Second Student",
            hashed_password="test-hash",
        ))
        with pytest.raises(IntegrityError):
            db.commit()

def test_get_user_by_email_ignores_case():
    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)

    with Session(engine) as db:
        db.add(User(
            id=1,
            email="Student@example.com",
            full_name="Test Student",
            hashed_password="test-hash",
        ))
        db.commit()

        user = get_user_by_email(db, "student@example.com")

        assert user is not None
        assert user.id == 1