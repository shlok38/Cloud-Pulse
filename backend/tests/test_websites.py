"""Website checks: validation, events, the website-down email, and the website APIs."""

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

import app.main as main_mod
from app.hosts import write_websites_file
from app.models import WebsiteCheckEvent, WebsiteCreate, internal_url_reason
from app.notifications import build_alert_email
from tests.test_api import ADMIN, NOW, VIEWER, FakeDB

# ---------- validation ----------

@pytest.mark.parametrize("url", [
    "https://example.com", "http://example.com:8080/health?x=1", "HTTPS://Example.com/Path",
    "http://192.168.1.10", "http://frontend/",
])
def test_website_url_accepted(url):
    assert WebsiteCreate(name="site", url=url).url.startswith(("http://", "https://"))


@pytest.mark.parametrize("url", [
    "example.com", "ftp://example.com", "https://", "https://user:pass@example.com",
    "https://exa mple.com", "https://example.com:99999", "javascript:alert(1)", "https://" + "a" * 2050,
])
def test_website_url_rejected(url):
    with pytest.raises(ValidationError):
        WebsiteCreate(name="site", url=url)


def test_check_event_validation():
    ev = WebsiteCheckEvent(event_id=uuid4(), website="blog", url="https://x.com", up=False,
                           status_code=None, response_ms=None, error="DNS", checked_at="2026-12-20T10:00:00")
    assert ev.checked_at.tzinfo is not None
    with pytest.raises(ValidationError):
        WebsiteCheckEvent(event_id=uuid4(), website="blog", url="https://x.com", up=True,
                          status_code=999, checked_at=NOW)


# ---------- files and emails ----------

def test_websites_file(tmp_path):
    path = tmp_path / "websites.json"
    write_websites_file(str(path), [{"name": "b", "url": "https://b.com", "id": 2},
                                    {"name": "a", "url": "https://a.com", "id": 1}])
    assert json.loads(path.read_text()) == [{"name": "a", "url": "https://a.com"},
                                            {"name": "b", "url": "https://b.com"}]


def test_website_down_email():
    subject, body = build_alert_email(
        host="my-blog", metric="website_down", severity="critical", value=503, threshold=0, unit="status",
        triggered_at=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc), base_url="http://localhost:3000",
        message="Website my-blog (https://blog.example) is DOWN: HTTP 503")
    assert subject == "[CloudPulse] DOWN: website my-blog"
    assert "HTTP 503" in body and "503" in body and "/app/websites" in body


# ---------- APIs ----------

class FakeWebsiteDB(FakeDB):
    def __init__(self):
        super().__init__()
        self.sites = []

    def list_websites(self, owner_id=None):
        return [s for s in self.sites if owner_id is None or s["owner_id"] == owner_id]

    def get_website(self, name):
        return next((s for s in self.sites if s["name"] == name), None)

    def count_websites(self, owner_id):
        return len(self.list_websites(owner_id))

    def add_website(self, name, url, owner_id, created_by):
        if any(s["name"] == name or (s["url"] == url and s["owner_id"] == owner_id) for s in self.sites):
            return None
        site = {"id": len(self.sites) + 1, "name": name, "url": url, "owner_id": owner_id,
                "created_by": created_by, "created_at": NOW, "last_up": None, "last_status_code": None,
                "last_response_ms": None, "last_error": None, "last_checked_at": None, "uptime_24h": None,
                "checks_24h": 0, "avg_response_ms_1h": None, "down_alert": False}
        self.sites.append(site)
        return site

    def delete_website(self, name):
        before = len(self.sites)
        self.sites = [s for s in self.sites if s["name"] != name]
        return len(self.sites) < before

    def website_history(self, name, minutes, limit=2000):
        return [{"up": True, "status_code": 200, "response_ms": 120.0, "error": None, "checked_at": NOW}]


@pytest.fixture
def websites_file(tmp_path, monkeypatch):
    path = tmp_path / "websites.json"
    monkeypatch.setattr(main_mod, "settings", main_mod.settings.__class__(
        **{**main_mod.settings.__dict__, "websites_file": str(path), "websites_per_user": 2}))
    return path


def test_admin_adds_lists_and_removes_website(client_with, websites_file):
    db = FakeWebsiteDB()
    client = client_with(db)
    r = client.post("/api/websites", json={"name": "my-blog", "url": "https://blog.example"})
    assert r.status_code == 201
    assert r.json()["owner_id"] == ADMIN["id"]
    assert json.loads(websites_file.read_text()) == [{"name": "my-blog", "url": "https://blog.example"}]
    assert client.post("/api/websites", json={"name": "my-blog", "url": "https://x.example"}).status_code == 409
    assert client.post("/api/websites", json={"name": "x", "url": "blog.example"}).status_code == 422
    # admins may add internal addresses (used by the smoke test)
    assert client.post("/api/websites", json={"name": "inside", "url": "http://frontend/"}).status_code == 201

    data = client.get("/api/websites").json()
    assert data["websites"][0]["state"] == "unknown"  # not checked yet
    assert data["limit"] is None
    assert client.get("/api/websites/my-blog/history").json()["count"] == 1
    assert client.get("/api/websites/nope/history").status_code == 404

    assert client.delete("/api/websites/my-blog").status_code == 200
    assert json.loads(websites_file.read_text()) == [{"name": "inside", "url": "http://frontend/"}]
    assert client.delete("/api/websites/my-blog").status_code == 404


def test_website_name_cannot_reuse_a_server_name(client_with, websites_file):
    client = client_with(FakeWebsiteDB())
    assert client.post("/api/websites", json={"name": "docker-host", "url": "https://a.com"}).status_code == 409


def test_website_states(client_with, websites_file):
    db = FakeWebsiteDB()
    for name in ("up-site", "failing-site", "down-site", "stale-site"):
        db.add_website(name, f"https://{name}.example", ADMIN["id"], "a")
    recent = datetime.now(timezone.utc) - timedelta(seconds=20)
    db.sites[0].update(last_up=True, last_checked_at=recent)
    db.sites[1].update(last_up=False, last_checked_at=recent)
    db.sites[2].update(last_up=False, last_checked_at=recent, down_alert=True)
    db.sites[3].update(last_up=True, last_checked_at=recent - timedelta(hours=1))
    data = client_with(db).get("/api/websites").json()
    assert [w["state"] for w in data["websites"]] == ["up", "failing", "down", "unknown"]
    assert data["summary"] == {"up": 1, "failing": 1, "down": 1, "unknown": 1}


def test_user_adds_and_sees_only_own_websites(client_with, websites_file):
    db = FakeWebsiteDB()
    db.add_website("admin-site", "https://admin.example", ADMIN["id"], ADMIN["email"])
    client = client_with(db, user=VIEWER)
    r = client.post("/api/websites", json={"name": "my-shop", "url": "https://shop.example"})
    assert r.status_code == 201 and r.json()["owner_id"] == VIEWER["id"]
    # the same URL as another user is fine
    assert client.post("/api/websites", json={"name": "dup", "url": "https://admin.example"}).status_code == 201

    data = client.get("/api/websites").json()
    assert sorted(w["name"] for w in data["websites"]) == ["dup", "my-shop"]
    assert all(w["mine"] for w in data["websites"])
    assert data["limit"] == 2
    # the checker file still contains every user's websites
    assert len(json.loads(websites_file.read_text())) == 3

    # someone else's website looks like it does not exist
    assert client.get("/api/websites/admin-site/history").status_code == 404
    assert client.delete("/api/websites/admin-site").status_code == 404
    assert db.get_website("admin-site") is not None


def test_user_website_limit(client_with, websites_file):
    client = client_with(FakeWebsiteDB(), user=VIEWER)
    assert client.post("/api/websites", json={"name": "a", "url": "https://a.com"}).status_code == 201
    assert client.post("/api/websites", json={"name": "b", "url": "https://b.com"}).status_code == 201
    r = client.post("/api/websites", json={"name": "c", "url": "https://c.com"})
    assert r.status_code == 409 and "at most 2" in r.json()["detail"]


@pytest.mark.parametrize("url", [
    "http://frontend/", "http://postgres:5432", "http://localhost:8000", "http://127.0.0.1",
    "http://10.0.0.5", "http://192.168.1.10", "http://172.18.0.3", "http://169.254.169.254/latest",
    "http://printer.local", "http://0.0.0.0",
])
def test_user_cannot_add_internal_urls(client_with, websites_file, url):
    client = client_with(FakeWebsiteDB(), user=VIEWER)
    r = client.post("/api/websites", json={"name": "x", "url": url})
    assert r.status_code == 422, url
    assert "can't be checked" in r.json()["detail"]


@pytest.mark.parametrize("url", ["https://example.com", "http://8.8.8.8", "https://sub.example.co.in:8443/x"])
def test_public_urls_are_not_internal(url):
    assert internal_url_reason(url) is None


def test_alert_list_is_scoped_for_regular_users(client_with):
    db = FakeDB()
    client_with(db, user=VIEWER).get("/api/alerts")
    assert db.alerts_viewer == VIEWER["id"]
    client_with(db).get("/api/alerts")
    assert db.alerts_viewer is None
