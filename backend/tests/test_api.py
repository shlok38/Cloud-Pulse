"""API tests with an in-memory fake database (no PostgreSQL or Kafka needed)."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from psycopg_pool import PoolTimeout

from app.main import app, get_current_user, get_db

NOW = datetime.now(timezone.utc)
THRESHOLDS = [
    {"metric": "cpu_percent", "unit": "percent", "warning": 70.0, "critical": 90.0, "updated_at": NOW},
    {"metric": "disk_percent", "unit": "percent", "warning": 80.0, "critical": 95.0, "updated_at": NOW},
    {"metric": "memory_percent", "unit": "percent", "warning": 80.0, "critical": 95.0, "updated_at": NOW},
    {"metric": "network_bytes_per_sec", "unit": "bytes_per_second", "warning": 5e7, "critical": 1e8,
     "updated_at": NOW},
]


class FakeDB:
    def __init__(self, latest=None, fail=False):
        self.latest = latest or []
        self.fail = fail
        self.updated = None

    def _check(self):
        if self.fail:
            raise PoolTimeout("no connection")

    def ping(self):
        return not self.fail

    def latest_metrics(self):
        self._check()
        return self.latest

    def get_thresholds(self):
        self._check()
        return THRESHOLDS

    def history(self, metric, minutes, limit):
        self._check()
        return []

    def list_alerts(self, status, limit):
        self._check()
        return []

    def add_audit(self, actor, action, detail=""):
        pass

    def update_threshold(self, metric, warning, critical):
        self._check()
        self.updated = (metric, warning, critical)
        return {"metric": metric, "unit": "percent", "warning": warning, "critical": critical,
                "updated_at": NOW}


ADMIN = {"id": 1, "email": "admin@example.com", "full_name": "Admin", "role": "admin",
         "is_active": True, "created_at": NOW, "last_login_at": None}
VIEWER = {**ADMIN, "id": 2, "email": "viewer@example.com", "role": "user"}


@pytest.fixture
def client_with():
    def make(db, user=ADMIN):
        app.dependency_overrides[get_db] = lambda: db
        if user is not None:
            app.dependency_overrides[get_current_user] = lambda: user
        return TestClient(app)  # no "with": lifespan (real DB/Kafka) is not started
    yield make
    app.dependency_overrides.clear()


def row(metric, value, unit="percent", age=5):
    return {"host": "docker-host", "metric": metric, "value": value, "unit": unit,
            "source": "prometheus", "collected_at": NOW - timedelta(seconds=age)}


def test_status_empty_is_unknown(client_with):
    body = client_with(FakeDB()).get("/api/status").json()
    assert body["overall"] == "unknown"
    assert body["metrics"] == []
    assert "No metrics" in body["message"]


def test_status_levels_and_missing_and_stale(client_with):
    db = FakeDB(latest=[
        row("cpu_percent", 95),                 # critical
        row("memory_percent", 50),              # ok
        row("disk_percent", 85, age=600),       # stale -> unknown
        # network missing -> unknown
    ])
    body = client_with(db).get("/api/status").json()
    levels = {m["metric"]: m["level"] for m in body["metrics"]}
    assert levels == {"cpu_percent": "critical", "memory_percent": "ok",
                      "disk_percent": "unknown", "network_bytes_per_sec": "unknown"}
    assert body["overall"] == "critical"


def test_history_rejects_unknown_metric(client_with):
    resp = client_with(FakeDB()).get("/api/metrics/history", params={"metric": "gpu"})
    assert resp.status_code == 422


def test_history_empty_is_safe(client_with):
    body = client_with(FakeDB()).get("/api/metrics/history", params={"metric": "cpu_percent"}).json()
    assert body["count"] == 0 and body["points"] == [] and body["unit"] == "percent"


def test_update_threshold_ok(client_with):
    db = FakeDB()
    resp = client_with(db).put("/api/thresholds/cpu_percent", json={"warning": 5, "critical": 10})
    assert resp.status_code == 200
    assert db.updated == ("cpu_percent", 5, 10)


@pytest.mark.parametrize("body", [
    {"warning": 90, "critical": 80},
    {"warning": 50, "critical": 150},
    {"warning": "abc", "critical": 10},
    {"warning": 10},
])
def test_update_threshold_invalid(client_with, body):
    resp = client_with(FakeDB()).put("/api/thresholds/cpu_percent", json=body)
    assert resp.status_code == 422


def test_update_threshold_unknown_metric(client_with):
    resp = client_with(FakeDB()).put("/api/thresholds/gpu", json={"warning": 1, "critical": 2})
    assert resp.status_code == 404


def test_database_down_returns_503(client_with):
    client = client_with(FakeDB(fail=True))
    assert client.get("/api/status").status_code == 503
    assert client.get("/api/alerts").status_code == 503
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["database"] == "down"


def test_viewer_cannot_change_thresholds(client_with):
    resp = client_with(FakeDB(), user=VIEWER).put("/api/thresholds/cpu_percent",
                                                  json={"warning": 5, "critical": 10})
    assert resp.status_code == 403


def test_data_endpoints_require_login(client_with):
    client = client_with(FakeDB(), user=None)
    for path in ("/api/status", "/api/alerts", "/api/thresholds", "/api/metrics/latest"):
        assert client.get(path).status_code == 401, path
    assert client.get("/api/health").status_code == 200
