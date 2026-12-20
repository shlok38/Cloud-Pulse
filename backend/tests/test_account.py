"""Personal alert rules, profile and password changes, and "forgot password"."""

import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.main as main_mod
from app.alerting import rule_condition_met
from app.auth import create_token, decode_token_claims, hash_password, issued_before_password_change
from app.main import app, get_db
from app.models import AlertRuleIn
from app.notifications import build_password_reset_email, build_rule_email
from tests.test_api import ADMIN, NOW, VIEWER, FakeDB

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def readings(values, step_seconds=10):
    return [(T0 + timedelta(seconds=i * step_seconds), v) for i, v in enumerate(values)]


# ---------- rule condition ----------

def test_rule_fires_only_after_duration():
    r = readings([50, 70, 70, 70, 70, 70, 70, 70, 70, 70, 70, 70, 70])  # 70 from t=10s to t=120s
    now = r[-1][0]
    assert rule_condition_met(r, "above", 60, 1, now)        # 110 s of matching readings
    assert not rule_condition_met(r, "above", 60, 2, now)    # needs 120 s
    assert rule_condition_met(r, "above", 60, 0, now)


def test_rule_run_is_broken_by_one_normal_reading():
    r = readings([70] * 10 + [40] + [70] * 3)
    assert not rule_condition_met(r, "above", 60, 1, r[-1][0])


def test_rule_below_and_not_met_cases():
    r = readings([5, 5, 5, 5, 5, 5, 5])
    assert rule_condition_met(r, "below", 10, 1, r[-1][0])
    assert not rule_condition_met(r, "above", 10, 0, r[-1][0])
    assert not rule_condition_met([], "above", 10, 0, T0)
    # equal to the threshold does not count
    assert not rule_condition_met(readings([60]), "above", 60, 0, T0)


# ---------- validation ----------

def test_rule_model_accepts_and_cleans():
    rule = AlertRuleIn(name="  High   memory ", metric="memory_percent", host="", operator="above",
                       threshold=60, duration_minutes=2)
    assert rule.name == "High memory" and rule.host is None and rule.enabled


@pytest.mark.parametrize("changes", [
    {"threshold": 150}, {"threshold": -1}, {"threshold": float("nan")}, {"duration_minutes": 61},
    {"operator": "equals"}, {"metric": "temperature"}, {"name": "   "},
])
def test_rule_model_rejects(changes):
    data = {"name": "r", "metric": "cpu_percent", "operator": "above", "threshold": 50, "duration_minutes": 1}
    with pytest.raises(ValidationError):
        AlertRuleIn(**{**data, **changes})


def test_network_rule_allows_large_threshold():
    AlertRuleIn(name="n", metric="network_bytes_per_sec", operator="above", threshold=5_000_000, duration_minutes=0)


# ---------- emails ----------

def test_rule_email_text():
    subject, body = build_rule_email(
        full_name="Asha", rule_name="High memory", host="docker-host", metric="memory_percent",
        operator="above", threshold=60, duration_minutes=2, value=73.4, unit="percent", since=T0,
        base_url="http://localhost:3000")
    assert subject == '[CloudPulse] Your rule "High memory": Memory usage on docker-host is above 60.0 %'
    assert "Current:   73.4 %" in body and "for 2 minutes" in body
    assert "http://localhost:3000/app/rules" in body


def test_reset_email_contains_link():
    subject, body = build_password_reset_email(full_name="Asha", link="http://x/reset-password?token=abc",
                                               minutes=30)
    assert "Reset your password" in subject and "http://x/reset-password?token=abc" in body and "30 minutes" in body


# ---------- session tokens ----------

def test_token_claims_and_password_change_cutoff():
    token = create_token(7, "s" * 40, 60)
    user_id, issued_at = decode_token_claims(token, "s" * 40)
    assert user_id == 7
    assert decode_token_claims(token, "t" * 40) is None
    issued = datetime.fromtimestamp(issued_at, timezone.utc)
    assert not issued_before_password_change(issued_at, None)
    assert issued_before_password_change(issued_at, issued + timedelta(seconds=5))
    assert not issued_before_password_change(issued_at, issued - timedelta(seconds=5))


def test_old_session_rejected_after_password_change(monkeypatch):
    user = {**VIEWER, "password_changed_at": datetime.now(timezone.utc) + timedelta(minutes=1)}

    class DB(FakeDB):
        def get_user_by_id(self, user_id):
            return user

    token = create_token(user["id"], main_mod.settings.jwt_secret, 60)
    app.dependency_overrides[get_db] = lambda: DB()
    try:
        r = TestClient(app).get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 401 and "password was changed" in r.json()["detail"]
        user["password_changed_at"] = None
        assert TestClient(app).get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    finally:
        app.dependency_overrides.clear()


# ---------- fakes ----------

class AccountDB(FakeDB):
    def __init__(self, password_hash=None):
        super().__init__()
        self.hosts.append({"id": 2, "name": "my-box", "address": None, "builtin": False, "kind": "agent",
                           "owner_id": VIEWER["id"], "created_by": VIEWER["email"], "created_at": NOW,
                           "last_metric_at": None})
        self.rules = []
        self.password_hash = password_hash
        self.resets = []      # dicts: token_hash, user_id, used
        self.queued = []

    # profile / password
    def update_profile(self, user_id, full_name):
        return {**VIEWER, "id": user_id, "full_name": full_name}

    def get_password_hash(self, user_id):
        return self.password_hash

    def set_password(self, user_id, password_hash):
        self.password_hash = password_hash
        return {**VIEWER, "id": user_id}

    def get_user_by_email(self, email):
        return {**VIEWER, "password_hash": self.password_hash} if email.lower() == VIEWER["email"] else None

    def create_password_reset(self, user, token_hash, minutes, subject, body, max_per_hour=3):
        self.resets.append({"token_hash": token_hash, "user_id": user["id"], "used": False})
        self.queued.append(body)
        return True

    def use_password_reset(self, token_hash, password_hash):
        for r in self.resets:
            if r["token_hash"] == token_hash and not r["used"]:
                r["used"] = True
                self.password_hash = password_hash
                return {**VIEWER}
        return None

    # rules
    def list_rules(self, user_id):
        return [r for r in self.rules if r["user_id"] == user_id]

    def count_rules(self, user_id):
        return len(self.list_rules(user_id))

    def add_rule(self, user_id, rule):
        row = {**rule, "id": len(self.rules) + 1, "user_id": user_id, "created_at": NOW, "updated_at": NOW}
        self.rules.append(row)
        return row

    def update_rule(self, rule_id, user_id, rule):
        for r in self.rules:
            if r["id"] == rule_id and r["user_id"] == user_id:
                r.update(rule)
                return r
        return None

    def delete_rule(self, rule_id, user_id):
        before = len(self.rules)
        self.rules = [r for r in self.rules if not (r["id"] == rule_id and r["user_id"] == user_id)]
        return len(self.rules) < before


RULE = {"name": "High memory", "metric": "memory_percent", "host": "my-box", "operator": "above",
        "threshold": 60, "duration_minutes": 2}


# ---------- rules API ----------

def test_rules_crud_and_ownership(client_with):
    db = AccountDB()
    client = client_with(db, user=VIEWER)
    r = client.post("/api/rules", json=RULE)
    assert r.status_code == 201 and r.json()["user_id"] == VIEWER["id"]
    rule_id = r.json()["id"]
    assert client.get("/api/rules").json()["rules"][0]["name"] == "High memory"

    assert client.put(f"/api/rules/{rule_id}", json={**RULE, "threshold": 75}).json()["threshold"] == 75
    assert client.post("/api/rules", json={**RULE, "host": "no-such-server"}).status_code == 422
    assert client.post("/api/rules", json={**RULE, "host": "docker-host"}).status_code == 422  # shared: admins only
    assert client.post("/api/rules", json={**RULE, "host": None}).status_code == 201  # any server

    other = client_with(db, user=ADMIN)
    assert other.get("/api/rules").json()["rules"] == []
    assert other.delete(f"/api/rules/{rule_id}").status_code == 404
    assert other.put(f"/api/rules/{rule_id}", json=RULE).status_code == 404

    client = client_with(db, user=VIEWER)  # overrides are app-wide: switch back to the owner
    assert client.delete(f"/api/rules/{rule_id}").status_code == 200
    assert client.delete(f"/api/rules/{rule_id}").status_code == 404


def test_rule_limit(client_with, monkeypatch):
    monkeypatch.setattr(main_mod, "RULES_PER_USER", 1)
    client = client_with(AccountDB(), user=VIEWER)
    assert client.post("/api/rules", json=RULE).status_code == 201
    assert client.post("/api/rules", json=RULE).status_code == 409


# ---------- profile and password API ----------

def test_update_profile(client_with):
    r = client_with(AccountDB(), user=VIEWER).put("/api/me/profile", json={"full_name": "  New   Name "})
    assert r.status_code == 200 and r.json()["full_name"] == "New Name"


def test_change_password(client_with):
    db = AccountDB(password_hash=hash_password("OldPass123", rounds=4))
    client = client_with(db, user=VIEWER)
    r = client.put("/api/me/password", json={"current_password": "wrong1234", "new_password": "NewPass456"})
    assert r.status_code == 400 and "incorrect" in r.json()["detail"]
    r = client.put("/api/me/password", json={"current_password": "OldPass123", "new_password": "OldPass123"})
    assert r.status_code == 400
    assert client.put("/api/me/password", json={"current_password": "OldPass123",
                                                "new_password": "weak"}).status_code == 422
    r = client.put("/api/me/password", json={"current_password": "OldPass123", "new_password": "NewPass456"})
    assert r.status_code == 200 and "cloudpulse_session" in r.headers.get("set-cookie", "")
    assert db.password_hash.startswith("$2")


def test_google_only_account_can_set_password_without_current(client_with):
    db = AccountDB(password_hash=None)
    r = client_with(db, user=VIEWER).put("/api/me/password", json={"new_password": "NewPass456"})
    assert r.status_code == 200 and db.password_hash


@pytest.fixture
def email_on(monkeypatch):
    monkeypatch.setattr(main_mod, "settings", main_mod.settings.__class__(
        **{**main_mod.settings.__dict__, "smtp_host": "mailpit", "smtp_from": "a@b.c",
           "app_base_url": "http://localhost:3000"}))


def test_forgot_password_same_answer_and_token_hashed(client_with, email_on):
    db = AccountDB(password_hash=hash_password("OldPass123", rounds=4))
    client = client_with(db, user=None)
    known = client.post("/api/auth/forgot-password", json={"email": VIEWER["email"]})
    unknown = client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    assert len(db.resets) == 1
    # the email holds the token; the database only its SHA-256 hash
    token = db.queued[0].split("token=")[1].split()[0]
    assert db.resets[0]["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in db.resets[0]["token_hash"]

    bad = client.post("/api/auth/reset-password", json={"token": "x" * 40, "new_password": "NewPass456"})
    assert bad.status_code == 400
    ok = client.post("/api/auth/reset-password", json={"token": token, "new_password": "NewPass456"})
    assert ok.status_code == 200 and "cloudpulse_session" in ok.headers.get("set-cookie", "")
    again = client.post("/api/auth/reset-password", json={"token": token, "new_password": "NewPass789"})
    assert again.status_code == 400  # single use


def test_forgot_password_without_email_configured(client_with, monkeypatch):
    monkeypatch.setattr(main_mod, "settings", main_mod.settings.__class__(
        **{**main_mod.settings.__dict__, "smtp_host": ""}))
    r = client_with(AccountDB(), user=None).post("/api/auth/forgot-password", json={"email": VIEWER["email"]})
    assert r.status_code == 503
