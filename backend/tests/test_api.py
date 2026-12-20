"""API tests with an in-memory fake database (no PostgreSQL or Kafka needed)."""

from datetime import datetime, timedelta, timezone

import pytest
from psycopg_pool import PoolTimeout

NOW = datetime.now(timezone.utc)
THRESHOLDS = [
    {"metric": "cpu_percent", "unit": "percent", "warning": 70.0, "critical": 90.0, "updated_at": NOW},
    {"metric": "disk_percent", "unit": "percent", "warning": 80.0, "critical": 95.0, "updated_at": NOW},
    {"metric": "memory_percent", "unit": "percent", "warning": 80.0, "critical": 95.0, "updated_at": NOW},
    {"metric": "network_bytes_per_sec", "unit": "bytes_per_second", "warning": 5e7, "critical": 1e8,
     "updated_at": NOW},
]


class FakeDB:
    def __init__(self, latest=None, fail=False, hosts=None):
        self.latest = latest or []
        self.fail = fail
        self.updated = None
        self.hosts = hosts if hosts is not None else [
            {"id": 1, "name": "docker-host", "address": "node-exporter:9100", "builtin": True,
             "created_by": None, "created_at": NOW, "last_metric_at": None}]
        self.history_args = None

    def list_hosts(self, viewer_id=None):
        self._check()
        return [h for h in self.hosts
                if viewer_id is None or h.get("owner_id") in (None, viewer_id)]

    def hidden_hosts(self, viewer_id):
        return [h["name"] for h in self.hosts if h.get("owner_id") not in (None, viewer_id)]

    def get_host(self, name):
        return next((h for h in self.hosts if h["name"] == name), None)

    def add_host(self, name, address, created_by):
        if any(h["name"] == name or h["address"] == address for h in self.hosts):
            return None
        host = {"id": len(self.hosts) + 1, "name": name, "address": address, "builtin": False,
                "created_by": created_by, "created_at": NOW, "last_metric_at": None}
        self.hosts.append(host)
        return host

    def delete_host(self, name):
        before = len(self.hosts)
        self.hosts = [h for h in self.hosts if h["name"] != name or h["builtin"]]
        return len(self.hosts) < before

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

    def history(self, metric, minutes, limit, host=None, exclude=None):
        self._check()
        self.history_args = (metric, minutes, limit, host)
        self.history_exclude = exclude
        return []

    def list_alerts(self, status, limit, host=None, viewer_id=None):
        self._check()
        self.alerts_viewer = viewer_id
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


def row(metric, value, unit="percent", age=5):
    return {"host": "docker-host", "metric": metric, "value": value, "unit": unit,
            "source": "prometheus", "collected_at": NOW - timedelta(seconds=age)}


def test_status_empty_is_unknown(client_with):
    body = client_with(FakeDB(hosts=[])).get("/api/status").json()
    assert body["overall"] == "unknown"
    assert body["metrics"] == []
    assert "No metrics" in body["message"]


def test_status_registered_host_without_data(client_with):
    body = client_with(FakeDB()).get("/api/status").json()
    assert body["all_hosts"] == ["docker-host"]
    assert body["overall"] == "unknown"
    assert all(m["value"] is None for m in body["metrics"])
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
