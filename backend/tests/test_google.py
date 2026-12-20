"""Sign in with Google. Google's token endpoint and key check are replaced with fakes."""

from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from test_auth import FakeUserDB

from app import google_oauth, main
from app.auth import COOKIE_NAME, LoginRateLimiter, hash_password
from app.main import app, get_db


@pytest.fixture
def db(monkeypatch):
    fake = FakeUserDB()
    app.dependency_overrides[get_db] = lambda: fake
    main.login_limiter = LoginRateLimiter()
    monkeypatch.setattr(main, "settings", main.settings.__class__(**{
        **main.settings.__dict__,
        "google_client_id": "test-client-id.apps.googleusercontent.com",
        "google_client_secret": "test-secret",
        "google_redirect_uri": "http://localhost:3000/api/auth/google/callback",
        "app_base_url": "http://localhost:3000",
        "allow_signup": True,
    }))
    yield fake
    app.dependency_overrides.clear()


def start_flow(client, next_path="/app"):
    """Hit /google/login and return (state, nonce) that Google would echo back."""
    resp = client.get("/api/auth/google/login", params={"next": next_path}, follow_redirects=False)
    assert resp.status_code == 302
    query = parse_qs(urlparse(resp.headers["location"]).query)
    return query["state"][0], query["nonce"][0]


def fake_google(monkeypatch, claims):
    monkeypatch.setattr(google_oauth, "exchange_code", lambda code, cid, secret, uri: "fake-id-token")
    monkeypatch.setattr(google_oauth, "verify_id_token", lambda token, cid: claims)


def claims_for(nonce, **extra):
    return {"sub": "google-123", "email": "Ada@Gmail.com", "email_verified": True,
            "name": "Ada Lovelace", "picture": "https://example.com/a.png", "nonce": nonce, **extra}


def test_providers_reports_google(db):
    body = TestClient(app).get("/api/auth/providers").json()
    assert body == {"password": True, "google": True, "signup": True}


def test_login_redirects_to_google_with_state_cookie(db):
    client = TestClient(app)
    resp = client.get("/api/auth/google/login", follow_redirects=False)
    url = urlparse(resp.headers["location"])
    query = parse_qs(url.query)
    assert url.netloc == "accounts.google.com"
    assert query["client_id"] == ["test-client-id.apps.googleusercontent.com"]
    assert query["redirect_uri"] == ["http://localhost:3000/api/auth/google/callback"]
    assert query["scope"] == ["openid email profile"]
    assert query["state"][0] and query["nonce"][0]
    assert google_oauth.STATE_COOKIE in resp.cookies


def test_callback_creates_user_and_session(db, monkeypatch):
    client = TestClient(app)
    state, nonce = start_flow(client, next_path="/app/alerts")
    fake_google(monkeypatch, claims_for(nonce))
    resp = client.get("/api/auth/google/callback", params={"code": "abc", "state": state}, follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "http://localhost:3000/app/alerts"
    assert COOKIE_NAME in resp.cookies
    me = client.get("/api/auth/me").json()
    assert me["email"] == "ada@gmail.com"
    assert me["role"] == "user"
    assert me["has_password"] is False and me["google_linked"] is True
    assert ("ada@gmail.com", "signup_google", "") in db.audit


def test_callback_links_existing_password_account(db, monkeypatch):
    db.create_user("ada@gmail.com", "Ada", hash_password("Engine123", rounds=4), role="admin")
    client = TestClient(app)
    state, nonce = start_flow(client)
    fake_google(monkeypatch, claims_for(nonce))
    client.get("/api/auth/google/callback", params={"code": "abc", "state": state}, follow_redirects=False)
    me = client.get("/api/auth/me").json()
    assert me["id"] == 1 and me["role"] == "admin" and me["google_linked"] is True
    assert len(db.users) == 1


def test_state_mismatch_rejected(db, monkeypatch):
    client = TestClient(app)
    _, nonce = start_flow(client)
    fake_google(monkeypatch, claims_for(nonce))
    resp = client.get("/api/auth/google/callback", params={"code": "abc", "state": "forged"},
                      follow_redirects=False)
    assert resp.headers["location"].endswith("/login?error=google_state")
    assert not db.users


def test_missing_state_cookie_rejected(db, monkeypatch):
    fake_google(monkeypatch, claims_for("n"))
    resp = TestClient(app).get("/api/auth/google/callback", params={"code": "abc", "state": "x"},
                               follow_redirects=False)
    assert resp.headers["location"].endswith("/login?error=google_state")


def test_nonce_mismatch_rejected(db, monkeypatch):
    client = TestClient(app)
    state, _ = start_flow(client)
    fake_google(monkeypatch, claims_for("some-other-nonce"))
    resp = client.get("/api/auth/google/callback", params={"code": "abc", "state": state}, follow_redirects=False)
    assert resp.headers["location"].endswith("/login?error=google_failed")


def test_unverified_email_rejected(db, monkeypatch):
    client = TestClient(app)
    state, nonce = start_flow(client)
    fake_google(monkeypatch, claims_for(nonce, email_verified=False))
    resp = client.get("/api/auth/google/callback", params={"code": "abc", "state": state}, follow_redirects=False)
    assert resp.headers["location"].endswith("/login?error=google_unverified")


def test_user_cancelled(db):
    client = TestClient(app)
    start_flow(client)
    resp = client.get("/api/auth/google/callback", params={"error": "access_denied"}, follow_redirects=False)
    assert resp.headers["location"].endswith("/login?error=google_cancelled")


def test_google_error_is_handled(db, monkeypatch):
    client = TestClient(app)
    state, _ = start_flow(client)

    def boom(*args):
        raise google_oauth.GoogleAuthError("token exchange failed")

    monkeypatch.setattr(google_oauth, "exchange_code", boom)
    resp = client.get("/api/auth/google/callback", params={"code": "abc", "state": state}, follow_redirects=False)
    assert resp.headers["location"].endswith("/login?error=google_failed")


def test_disabled_account_rejected(db, monkeypatch):
    db.create_user("ada@gmail.com", "Ada", None, google_sub="google-123")
    db.users[1]["is_active"] = False
    client = TestClient(app)
    state, nonce = start_flow(client)
    fake_google(monkeypatch, claims_for(nonce))
    resp = client.get("/api/auth/google/callback", params={"code": "abc", "state": state}, follow_redirects=False)
    assert resp.headers["location"].endswith("/login?error=account_disabled")


def test_open_redirect_blocked(db, monkeypatch):
    client = TestClient(app)
    state, nonce = start_flow(client, next_path="//evil.example.com")
    fake_google(monkeypatch, claims_for(nonce))
    resp = client.get("/api/auth/google/callback", params={"code": "abc", "state": state}, follow_redirects=False)
    assert resp.headers["location"] == "http://localhost:3000/app"


def test_google_only_account_cannot_use_password(db):
    db.create_user("ada@gmail.com", "Ada", None, google_sub="google-123")
    resp = TestClient(app).post("/api/auth/login", json={"email": "ada@gmail.com", "password": "anything1"})
    assert resp.status_code == 401


def test_google_disabled_when_not_configured(db, monkeypatch):
    monkeypatch.setattr(main, "settings", main.settings.__class__(**{
        **main.settings.__dict__, "google_client_id": "", "google_client_secret": ""}))
    client = TestClient(app)
    assert client.get("/api/auth/providers").json()["google"] is False
    resp = client.get("/api/auth/google/login", follow_redirects=False)
    assert resp.headers["location"].endswith("/login?error=google_not_configured")
