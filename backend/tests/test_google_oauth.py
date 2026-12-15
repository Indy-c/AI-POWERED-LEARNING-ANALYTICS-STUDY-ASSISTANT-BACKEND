import pytest

def test_pkce_challenge_matches_rfc_example():
    from app.domains.auth.google_oauth import make_pkce_challenge

    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"

    assert make_pkce_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"

def test_google_authorization_url_has_expected_parameters():
    from urllib.parse import parse_qs, urlsplit

    from app.domains.auth.google_oauth import build_google_authorization_url

    url = build_google_authorization_url(
        client_id="test-client.apps.googleusercontent.com",
        redirect_uri="http://127.0.0.1:8000/auth/google/callback",
        state="test-state",
        nonce="test-nonce",
        code_challenge="test-challenge",
    )
    parsed = urlsplit(url)

    assert (parsed.scheme, parsed.netloc, parsed.path) == (
        "https", "accounts.google.com", "/o/oauth2/v2/auth",
    )
    assert parse_qs(parsed.query) == {
        "client_id": ["test-client.apps.googleusercontent.com"],
        "redirect_uri": ["http://127.0.0.1:8000/auth/google/callback"],
        "response_type": ["code"],
        "scope": ["openid email profile"],
        "state": ["test-state"],
        "nonce": ["test-nonce"],
        "code_challenge": ["test-challenge"],
        "code_challenge_method": ["S256"],
    }

def test_exchange_google_code_returns_the_id_token():
    from urllib.parse import parse_qs

    from httpx import Client, MockTransport, Response

    from app.domains.auth.google_oauth import exchange_google_code

    callback = "http://127.0.0.1:8000/auth/google/callback"

    def google_reply(request):
        assert request.method == "POST"
        assert str(request.url) == "https://oauth2.googleapis.com/token"
        assert parse_qs(request.content.decode("ascii")) == {
            "grant_type": ["authorization_code"],
            "code": ["test-code"],
            "client_id": ["test-client"],
            "client_secret": ["fake-secret"],
            "redirect_uri": [callback],
            "code_verifier": ["test-verifier"],
        }
        return Response(200, json={
            "id_token": "test-id-token",
            "access_token": "unused-access-token",
        })

    with Client(transport=MockTransport(google_reply)) as client:
        token = exchange_google_code(
            client, code="test-code", client_id="test-client",
            client_secret="fake-secret", redirect_uri=callback,
            verifier="test-verifier",
        )

    assert token == "test-id-token"

@pytest.mark.parametrize(("overrides", "valid"), [
    ({}, True),
    ({"nonce": "wrong-nonce"}, False),
    ({"email_verified": False}, False),
    ({"sub": ""}, False),
])
def test_verify_google_identity_checks_claims(monkeypatch, overrides, valid):
    from hashlib import sha256

    from app.domains.auth.google_oauth import GoogleOAuthError, verify_google_identity

    def verified_claims(token, request, audience):
        assert token == "test-id-token"
        assert audience == "test-client"
        return {
            "sub": "google-test-user-123",
            "email": "google-student@example.com",
            "email_verified": True,
            "name": "Google Student",
            "nonce": "original-nonce",
            **overrides,
        }

    monkeypatch.setattr("google.oauth2.id_token.verify_oauth2_token", verified_claims)
    nonce_hash = sha256(b"original-nonce").hexdigest()

    if not valid:
        with pytest.raises(GoogleOAuthError):
            verify_google_identity("test-id-token", client_id="test-client", expected_nonce_hash=nonce_hash)
    else:
        identity = verify_google_identity(
            "test-id-token", client_id="test-client", expected_nonce_hash=nonce_hash,
        )
        assert identity.subject == "google-test-user-123"
        assert identity.email == "google-student@example.com"
        assert identity.full_name == "Google Student"