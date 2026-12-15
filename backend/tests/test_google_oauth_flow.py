import pytest

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from hashlib import sha256
from urllib.parse import parse_qs, urlsplit
from app.domains.users.model import User


def test_pending_google_sign_in_can_be_saved():
    from app.domains.auth.model import GoogleOAuthFlow

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)
    GoogleOAuthFlow.__table__.create(engine)

    state_hash = "a" * 64
    with Session(engine) as db:
        db.add(GoogleOAuthFlow(
            state_hash=state_hash,
            nonce_hash="b" * 64,
            google_code_verifier="c" * 43,
            browser_challenge="d" * 43,
            intent="sign_in",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        ))
        db.commit()
        db.expunge_all()

        flow = db.get(GoogleOAuthFlow, state_hash)
        assert flow is not None
        assert flow.status == "pending"
        assert flow.user_id is None

def test_start_google_sign_in_saves_the_pending_flow():
    from app.domains.auth.google_oauth import make_pkce_challenge
    from app.domains.auth.google_service import start_google_sign_in
    from app.domains.auth.model import GoogleOAuthFlow

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)
    GoogleOAuthFlow.__table__.create(engine)

    with Session(engine) as db:
        url = start_google_sign_in(
            db,
            client_id="test-client",
            redirect_uri="http://127.0.0.1:8000/auth/google/callback",
            browser_challenge="d" * 43,
        )

    query = parse_qs(urlsplit(url).query)
    state_hash = sha256(query["state"][0].encode("ascii")).hexdigest()

    with Session(engine) as db:
        flow = db.get(GoogleOAuthFlow, state_hash)
        assert flow is not None
        assert flow.intent == "sign_in"
        assert flow.browser_challenge == "d" * 43
        assert flow.nonce_hash == sha256(query["nonce"][0].encode("ascii")).hexdigest()
        assert query["code_challenge"] == [make_pkce_challenge(flow.google_code_verifier)]

def test_google_callback_can_claim_a_flow_only_once():
    from app.domains.auth.google_service import claim_google_callback, start_google_sign_in
    from app.domains.auth.model import GoogleOAuthFlow

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)
    GoogleOAuthFlow.__table__.create(engine)

    with Session(engine) as db:
        url = start_google_sign_in(
            db,
            client_id="test-client",
            redirect_uri="http://127.0.0.1:8000/auth/google/callback",
            browser_challenge="A" * 43,
        )
        state = parse_qs(urlsplit(url).query)["state"][0]

        claim = claim_google_callback(db, state)
        assert claim is not None
        assert claim.google_code_verifier

    with Session(engine) as db:
        assert claim_google_callback(db, state) is None
        state_hash = sha256(state.encode("ascii")).hexdigest()
        flow = db.get(GoogleOAuthFlow, state_hash)
        assert flow.status == "processing"
        assert flow.google_code_verifier is None

def test_google_callback_rejects_expired_flow():
    from app.domains.auth.google_service import claim_google_callback
    from app.domains.auth.model import GoogleOAuthFlow

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)
    GoogleOAuthFlow.__table__.create(engine)

    state = "expired-test-state"
    with Session(engine) as db:
        db.add(GoogleOAuthFlow(
            state_hash=sha256(state.encode("ascii")).hexdigest(),
            nonce_hash="b" * 64,
            google_code_verifier="c" * 43,
            browser_challenge="A" * 43,
            intent="sign_in",
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        ))
        db.commit()

        assert claim_google_callback(db, state) is None

def test_verified_google_identity_creates_one_handoff():
    from app.domains.auth.google_oauth import GoogleIdentity
    from app.domains.auth.google_service import (
        claim_google_callback, save_google_handoff, start_google_sign_in,
    )
    from app.domains.auth.model import GoogleOAuthFlow

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)
    GoogleOAuthFlow.__table__.create(engine)

    with Session(engine) as db:
        url = start_google_sign_in(
            db, client_id="test-client",
            redirect_uri="http://127.0.0.1:8000/auth/google/callback",
            browser_challenge="A" * 43,
        )
        state = parse_qs(urlsplit(url).query)["state"][0]
        claim = claim_google_callback(db, state)
        assert claim is not None

        identity = GoogleIdentity("google-user-123", "student@example.com", "Test Student")
        code = save_google_handoff(db, state_hash=claim.state_hash, identity=identity)

        assert code
        flow = db.get(GoogleOAuthFlow, claim.state_hash)
        assert flow.status == "ready"
        assert flow.handoff_hash == sha256(code.encode("ascii")).hexdigest()
        assert flow.verified_subject == "google-user-123"
        assert save_google_handoff(db, state_hash=claim.state_hash, identity=identity) is None

def test_google_handoff_requires_browser_verifier_and_is_single_use():
    from app.domains.auth.google_oauth import GoogleIdentity, make_pkce_challenge
    from app.domains.auth.google_service import (
        claim_google_callback, redeem_google_sign_in_handoff,
        save_google_handoff, start_google_sign_in,
    )
    from app.domains.auth.model import GoogleOAuthFlow

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)
    GoogleOAuthFlow.__table__.create(engine)

    verifier = "v" * 43
    identity = GoogleIdentity("google-user-123", "student@example.com", "Test Student")
    with Session(engine) as db:
        url = start_google_sign_in(
            db, client_id="test-client",
            redirect_uri="http://127.0.0.1:8000/auth/google/callback",
            browser_challenge=make_pkce_challenge(verifier),
        )
        state = parse_qs(urlsplit(url).query)["state"][0]
        claim = claim_google_callback(db, state)
        assert claim is not None
        code = save_google_handoff(db, state_hash=claim.state_hash, identity=identity)
        assert code

        assert redeem_google_sign_in_handoff(db, code, "w" * 43) is None
        assert redeem_google_sign_in_handoff(db, code, verifier) == identity

    with Session(engine) as db:
        assert redeem_google_sign_in_handoff(db, code, verifier) is None

def test_google_sign_in_reuses_user_by_subject():
    from app.domains.auth.google_oauth import GoogleIdentity
    from app.domains.auth.google_service import get_or_create_google_user

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)

    with Session(engine) as db:
        first = get_or_create_google_user(
            db, GoogleIdentity("google-123", "first@example.com", "Test Student"),
        )
        assert first.role == "student"
        first.role = "admin"
        db.commit()
        again = get_or_create_google_user(
            db, GoogleIdentity("google-123", "changed@example.com", "Test Student"),
        )

        assert again.id == first.id
        assert again.role == "admin"
        assert again.email == "first@example.com"
        assert again.hashed_password is None


def test_google_sign_in_does_not_link_accounts_by_email():
    from app.domains.auth.google_oauth import GoogleIdentity
    from app.domains.auth.google_service import GoogleAccountConflict, get_or_create_google_user

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)

    with Session(engine) as db:
        db.add(User(id=1, email="Student@example.com", full_name="Test Student", hashed_password="test-hash"))
        db.commit()

        with pytest.raises(GoogleAccountConflict):
            get_or_create_google_user(
                db, GoogleIdentity("different-google-id", "student@example.com", "Test Student"),
            )

        assert db.get(User, 1).google_subject is None

def test_google_link_flow_binds_to_user_and_session_version():
    from app.domains.auth.google_service import start_google_account_action
    from app.domains.auth.model import GoogleOAuthFlow

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)
    GoogleOAuthFlow.__table__.create(engine)

    with Session(engine) as db:
        user = User(
            id=1, email="student@example.com", full_name="Test Student",
            hashed_password="test-hash", session_version=3,
        )
        db.add(user)
        db.commit()

        url = start_google_account_action(
            db, user=user, intent="link",
            client_id="test-client",
            redirect_uri="http://127.0.0.1:8000/auth/google/callback",
            browser_challenge="A" * 43,
        )

        query = parse_qs(urlsplit(url).query)
        flow = db.get(GoogleOAuthFlow, sha256(query["state"][0].encode("ascii")).hexdigest())
        assert flow is not None
        assert flow.intent == "link"
        assert flow.user_id == user.id
        assert flow.session_version == 3
        assert query["prompt"] == ["select_account"]

@pytest.mark.parametrize("session_changed", [False, True])
def test_google_link_handoff_is_bound_to_account(session_changed):
    from app.domains.auth.google_oauth import GoogleIdentity, make_pkce_challenge
    from app.domains.auth.google_service import (
        claim_google_callback, redeem_google_account_handoff,
        redeem_google_sign_in_handoff, save_google_handoff, start_google_account_action,
    )
    from app.domains.auth.model import GoogleOAuthFlow

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)
    GoogleOAuthFlow.__table__.create(engine)

    verifier = "v" * 43
    identity = GoogleIdentity("google-123", "student@example.com", "Test Student")
    with Session(engine) as db:
        owner = User(email="student@example.com", full_name="Student", hashed_password="test-hash")
        other = User(email="other@example.com", full_name="Other Student", hashed_password="test-hash")
        db.add_all([owner, other])
        db.commit()

        url = start_google_account_action(
            db, user=owner, intent="link", client_id="test-client",
            redirect_uri="http://127.0.0.1:8000/auth/google/callback",
            browser_challenge=make_pkce_challenge(verifier),
        )
        state = parse_qs(urlsplit(url).query)["state"][0]
        claim = claim_google_callback(db, state)
        assert claim is not None
        code = save_google_handoff(db, state_hash=claim.state_hash, identity=identity)
        assert code

        assert redeem_google_sign_in_handoff(db, code, verifier) is None
        assert redeem_google_account_handoff(db, code, verifier, user=other, intent="link") is None

        if session_changed:
            owner.session_version += 1
            db.commit()

        result = redeem_google_account_handoff(db, code, verifier, user=owner, intent="link")
        assert result == (None if session_changed else identity)

@pytest.mark.parametrize(("google_email", "should_link"), [
    ("student@example.com", True),
    ("other@example.com", False),
])
def test_connect_google_requires_matching_email(google_email, should_link):
    from app.domains.auth.google_oauth import GoogleIdentity
    from app.domains.auth.google_service import (
        GoogleAccountConflict, get_or_create_google_user, link_google_account,
    )

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)

    with Session(engine) as db:
        user = User(email="Student@example.com", full_name="Test Student", hashed_password="test-hash")
        db.add(user)
        db.commit()
        identity = GoogleIdentity("google-123", google_email, "Google Student")

        if should_link:
            link_google_account(db, user_id=user.id, expected_version=user.session_version, identity=identity)
            db.refresh(user)
            assert user.google_subject == "google-123"
            assert user.hashed_password == "test-hash"
            assert get_or_create_google_user(db, identity).id == user.id
        else:
            with pytest.raises(GoogleAccountConflict):
                link_google_account(db, user_id=user.id, expected_version=user.session_version, identity=identity)
            db.refresh(user)
            assert user.google_subject is None

def test_start_google_sign_in_removes_expired_flows():
    from app.domains.auth.google_service import start_google_sign_in
    from app.domains.auth.model import GoogleOAuthFlow

    engine = create_engine("sqlite:///:memory:")
    User.__table__.create(engine)
    GoogleOAuthFlow.__table__.create(engine)
    now = datetime.now(timezone.utc)

    with Session(engine) as db:
        db.add_all([
            GoogleOAuthFlow(
                state_hash="a" * 64, nonce_hash="b" * 64, browser_challenge="A" * 43,
                intent="sign_in", status="ready", verified_email="old@example.com",
                expires_at=now - timedelta(minutes=1),
            ),
            GoogleOAuthFlow(
                state_hash="c" * 64, nonce_hash="d" * 64, browser_challenge="A" * 43,
                intent="sign_in", google_code_verifier="v" * 43,
                expires_at=now + timedelta(minutes=5),
            ),
        ])
        db.commit()

        start_google_sign_in(
            db, client_id="test-client",
            redirect_uri="http://127.0.0.1:8000/auth/google/callback",
            browser_challenge="A" * 43,
        )

        assert db.get(GoogleOAuthFlow, "a" * 64) is None
        assert db.get(GoogleOAuthFlow, "c" * 64) is not None
