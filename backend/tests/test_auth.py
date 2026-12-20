"""Login, signup, sessions and admin rules, using an in-memory fake database."""

import itertools
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import main
from app.auth import (
    COOKIE_NAME,
    LoginRateLimiter,
    create_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.main import app, get_db

NOW = datetime.now(timezone.utc)


class FakeUserDB:
    def __init__(self):
        self.users = {}
        self.audit = []
        self._ids = itertools.count(1)

    def _public(self, u):
        out = {k: v for k, v in u.items() if k not in ("password_hash", "google_sub")}
        out["has_password"] = u["password_hash"] is not None
        out["google_linked"] = u["google_sub"] is not None
        return out

    def create_user(self, email, full_name, password_hash, role="user", google_sub=None, avatar_url=None):
        if any(u["email"].lower() == email.lower() for u in self.users.values()):
            return None
        uid = next(self._ids)
        self.users[uid] = {"id": uid, "email": email, "full_name": full_name, "role": role,
                           "is_active": True, "created_at": NOW, "last_login_at": None,
                           "password_hash": password_hash, "google_sub": google_sub, "avatar_url": avatar_url,
                           "email_alerts": False, "alert_min_severity": "warning"}
        return self._public(self.users[uid])

    def get_user_by_google_sub(self, sub):
        return next((self._public(u) for u in self.users.values() if u["google_sub"] == sub), None)

    def link_google(self, uid, sub, avatar_url):
        self.users[uid]["google_sub"] = sub
        self.users[uid]["avatar_url"] = avatar_url or self.users[uid]["avatar_url"]
        return self._public(self.users[uid])

    def create_google_user(self, email, full_name, sub, avatar_url):
        return self.create_user(email, full_name, None, google_sub=sub, avatar_url=avatar_url)

    def update_settings(self, uid, email_alerts, alert_min_severity):
        self.users[uid].update(email_alerts=email_alerts, alert_min_severity=alert_min_severity)
        return self._public(self.users[uid])

    def get_user_by_email(self, email):
        u = next((u for u in self.users.values() if u["email"].lower() == email.lower()), None)
        return {**self._public(u), "password_hash": u["password_hash"]} if u else None

    def get_user_by_id(self, uid):
        u = self.users.get(uid)
        return self._public(u) if u else None

    def list_users(self):
        return [self._public(u) for u in self.users.values()]

    def update_user(self, uid, role, is_active):
        u = self.users[uid]
        if role is not None:
            u["role"] = role
        if is_active is not None:
            u["is_active"] = is_active
        return self._public(u)

    def delete_user(self, uid):
        return self.users.pop(uid, None) is not None

    def count_active_admins(self):
        return sum(1 for u in self.users.values() if u["role"] == "admin" and u["is_active"])

    def touch_login(self, uid):
        self.users[uid]["last_login_at"] = NOW

    def add_audit(self, actor, action, detail=""):
        self.audit.append((actor, action, detail))

    def list_audit(self, limit):
        return [{"actor_email": a, "action": b, "detail": c} for a, b, c in self.audit][:limit]


@pytest.fixture
def db():
    fake = FakeUserDB()
    app.dependency_overrides[get_db] = lambda: fake
    main.login_limiter = LoginRateLimiter(max_failures=3, window_seconds=300)
    yield fake
    app.dependency_overrides.clear()


def make_admin(db, email="admin@example.com", password="Admin12345"):
    user = db.create_user(email, "Admin", hash_password(password, rounds=4), role="admin")
    return user


def signed_in(email, password):
    client = TestClient(app)
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return client


# ---------- unit level ----------

def test_password_hash_roundtrip():
    h = hash_password("Secret123", rounds=4)
    assert h != "Secret123"
    assert verify_password("Secret123", h)
    assert not verify_password("secret123", h)
    assert not verify_password("Secret123", "not-a-hash")


def test_token_roundtrip_and_tamper():
    token = create_token(42, "x" * 40, expire_minutes=5)
    assert decode_token(token, "x" * 40) == 42
    assert decode_token(token, "y" * 40) is None
    assert decode_token(token + "a", "x" * 40) is None
    assert decode_token(create_token(42, "x" * 40, expire_minutes=-1), "x" * 40) is None


def test_rate_limiter_blocks_after_failures():
    lim = LoginRateLimiter(max_failures=2, window_seconds=60)
    assert lim.retry_after("a") == 0
    lim.record_failure("a")
    lim.record_failure("a")
    assert lim.retry_after("a") > 0
    assert lim.retry_after("b") == 0
    lim.reset("a")
    assert lim.retry_after("a") == 0


# ---------- signup / login ----------

def test_signup_creates_user_and_session(db):
    client = TestClient(app)
    resp = client.post("/api/auth/signup",
                       json={"full_name": "  Ada   Lovelace ", "email": "Ada@Example.com", "password": "Engine123"})
    assert resp.status_code == 201
    body = resp.json()
    assert body["user"]["email"] == "ada@example.com"
    assert body["user"]["full_name"] == "Ada Lovelace"
    assert body["user"]["role"] == "user"
    assert "password_hash" not in body["user"]
    assert COOKIE_NAME in resp.cookies
    assert client.get("/api/auth/me").json()["email"] == "ada@example.com"


@pytest.mark.parametrize("payload", [
    {"full_name": "A", "email": "not-an-email", "password": "Engine123"},
    {"full_name": "A", "email": "a@b.co", "password": "short1"},
    {"full_name": "A", "email": "a@b.co", "password": "nodigitshere"},
    {"full_name": "   ", "email": "a@b.co", "password": "Engine123"},
])
def test_signup_validation(db, payload):
    assert TestClient(app).post("/api/auth/signup", json=payload).status_code == 422


def test_signup_duplicate_email_case_insensitive(db):
    client = TestClient(app)
    ok = {"full_name": "A", "email": "a@b.co", "password": "Engine123"}
    assert client.post("/api/auth/signup", json=ok).status_code == 201
    assert client.post("/api/auth/signup", json={**ok, "email": "A@B.CO"}).status_code == 409


def test_signup_can_be_disabled(db, monkeypatch):
    monkeypatch.setattr(main, "settings", main.settings.__class__(**{**main.settings.__dict__,
                                                                    "allow_signup": False}))
    resp = TestClient(app).post("/api/auth/signup",
                                json={"full_name": "A", "email": "a@b.co", "password": "Engine123"})
    assert resp.status_code == 403


def test_login_success_and_bearer_token(db):
    make_admin(db)
    resp = TestClient(app).post("/api/auth/login", json={"email": "ADMIN@example.com", "password": "Admin12345"})
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    me = TestClient(app).get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200 and me.json()["role"] == "admin"
    assert ("admin@example.com", "login", "") in db.audit


def test_login_wrong_password_then_rate_limited(db):
    make_admin(db)
    client = TestClient(app)
    for _ in range(3):
        resp = client.post("/api/auth/login", json={"email": "admin@example.com", "password": "wrong"})
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Incorrect email or password."
    blocked = client.post("/api/auth/login", json={"email": "admin@example.com", "password": "Admin12345"})
    assert blocked.status_code == 429


def test_unknown_email_gives_same_error(db):
    resp = TestClient(app).post("/api/auth/login", json={"email": "nobody@example.com", "password": "x"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Incorrect email or password."


def test_disabled_user_cannot_login_and_session_stops_working(db):
    make_admin(db)
    db.create_user("u@example.com", "U", hash_password("User12345", rounds=4))
    client = signed_in("u@example.com", "User12345")
    assert client.get("/api/auth/me").status_code == 200
    db.users[2]["is_active"] = False
    assert client.get("/api/auth/me").status_code == 401
    resp = TestClient(app).post("/api/auth/login", json={"email": "u@example.com", "password": "User12345"})
    assert resp.status_code == 403


def test_logout_clears_cookie(db):
    make_admin(db)
    client = signed_in("admin@example.com", "Admin12345")
    client.post("/api/auth/logout")
    assert client.get("/api/auth/me").status_code == 401


def test_garbage_token_rejected(db):
    resp = TestClient(app).get("/api/auth/me", headers={"Authorization": "Bearer garbage"})
    assert resp.status_code == 401


# ---------- admin panel rules ----------

def test_non_admin_blocked_from_admin_routes(db):
    make_admin(db)
    db.create_user("u@example.com", "U", hash_password("User12345", rounds=4))
    client = signed_in("u@example.com", "User12345")
    assert client.get("/api/admin/users").status_code == 403
    assert client.patch("/api/admin/users/1", json={"role": "user"}).status_code == 403
    assert client.delete("/api/admin/users/1").status_code == 403


def test_admin_promotes_disables_and_deletes(db):
    make_admin(db)
    db.create_user("u@example.com", "U", hash_password("User12345", rounds=4))
    client = signed_in("admin@example.com", "Admin12345")
    assert len(client.get("/api/admin/users").json()["users"]) == 2
    assert client.patch("/api/admin/users/2", json={"role": "admin"}).json()["role"] == "admin"
    assert client.patch("/api/admin/users/2", json={"is_active": False}).json()["is_active"] is False
    assert client.delete("/api/admin/users/2").status_code == 200
    assert client.delete("/api/admin/users/2").status_code == 404
    actions = [a for _, a, _ in db.audit]
    assert "user_updated" in actions and "user_deleted" in actions


def test_admin_cannot_lock_themselves_out(db):
    make_admin(db)
    client = signed_in("admin@example.com", "Admin12345")
    assert client.patch("/api/admin/users/1", json={"role": "user"}).status_code == 400
    assert client.patch("/api/admin/users/1", json={"is_active": False}).status_code == 400
    assert client.delete("/api/admin/users/1").status_code == 400


def test_user_update_needs_a_field(db):
    make_admin(db)
    client = signed_in("admin@example.com", "Admin12345")
    assert client.patch("/api/admin/users/1", json={}).status_code == 422
