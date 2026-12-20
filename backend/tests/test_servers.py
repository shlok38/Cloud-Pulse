"""User servers with the CloudPulse agent: API, ingest, privacy, and the agent script itself."""

import hashlib
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest

import app.main as main_mod
from app.hosts import targets_document
from app.models import AgentReport
from tests.test_api import ADMIN, NOW, VIEWER, FakeDB

AGENT_PATH = Path(__file__).resolve().parents[2] / "frontend" / "public" / "agent" / "cloudpulse_agent.py"
OTHER = {**VIEWER, "id": 3, "email": "other@example.com"}


def load_agent():
    spec = importlib.util.spec_from_file_location("cloudpulse_agent", AGENT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------- the agent script (pure parts; psutil is not needed) ----------

def test_agent_url_and_report():
    agent = load_agent()
    assert agent.normalize_url(" https://cloudpulse.example.com/ ") == "https://cloudpulse.example.com"
    for bad in ("cloudpulse.example.com", "ftp://x", "https://"):
        with pytest.raises(ValueError):
            agent.normalize_url(bad)
    report = agent.build_report(cpu=101, memory=55.556, disk=-1, network=None, description="Linux / box / agent 1.0")
    assert report == {"cpu_percent": 100.0, "memory_percent": 55.56, "disk_percent": 0.0,
                      "agent": "Linux / box / agent 1.0"}
    AgentReport(**report)  # what the agent sends is what the API accepts


def test_agent_network_rate():
    agent = load_agent()
    rate = agent.NetworkRate()
    assert rate.update(1000, 10.0) is None          # first reading: no rate yet
    assert rate.update(6000, 20.0) == 500.0          # 5000 bytes in 10 s
    assert rate.update(100, 30.0) is None            # counters reset (reboot): skip


def test_agent_refuses_bad_token(capsys):
    agent = load_agent()
    with pytest.raises(SystemExit):
        agent.main(["--url", "https://x.example", "--token", "wrong"])


# ---------- events and Prometheus targets ----------

def test_agent_events_match_the_collector_format():
    report = AgentReport(cpu_percent=12.3456, memory_percent=40, disk_percent=70, network_bytes_per_sec=None)
    events = main_mod.agent_events("my-laptop", report, NOW)
    assert [e["metric"] for e in events] == ["cpu_percent", "memory_percent", "disk_percent"]
    assert events[0]["value"] == 12.346 and events[0]["unit"] == "percent" and events[0]["source"] == "agent"
    from app.models import MetricEvent
    for e in events:
        MetricEvent(**e)  # the consumer will accept them


def test_agent_servers_are_not_scraped_by_prometheus():
    doc = targets_document([
        {"name": "web-1", "address": "10.0.0.5:9100", "builtin": False, "kind": "exporter"},
        {"name": "my-laptop", "address": None, "builtin": False, "kind": "agent"},
    ])
    assert doc == [{"targets": ["10.0.0.5:9100"], "labels": {"host": "web-1"}}]


@pytest.mark.parametrize("bad", [{"cpu_percent": 150}, {"memory_percent": -1}, {"network_bytes_per_sec": -5}])
def test_agent_report_validation(bad):
    data = {"cpu_percent": 10, "memory_percent": 10, "disk_percent": 10}
    with pytest.raises(ValueError):
        AgentReport(**{**data, **bad})


# ---------- API ----------

class ServersDB(FakeDB):
    def __init__(self):
        super().__init__()
        self.agent_info = {}

    def get_website(self, name):
        return {"name": name, "owner_id": 1} if name == "taken-site" else None

    def get_host(self, name):
        return next((h for h in self.hosts if h["name"] == name), None)

    def add_agent_host(self, name, owner_id, created_by, token_hash):
        if self.get_host(name):
            return None
        host = {"id": len(self.hosts) + 1, "name": name, "address": None, "builtin": False, "kind": "agent",
                "owner_id": owner_id, "created_by": created_by, "created_at": NOW, "last_metric_at": None,
                "token_hash": token_hash}
        self.hosts.append(host)
        return {k: v for k, v in host.items() if k != "token_hash"}

    def count_agent_hosts(self, owner_id):
        return sum(1 for h in self.hosts if h.get("kind") == "agent" and h.get("owner_id") == owner_id)

    def set_agent_token(self, name, token_hash):
        self.get_host(name)["token_hash"] = token_hash
        return True

    def host_for_agent_token(self, token_hash):
        return next((h for h in self.hosts if h.get("token_hash") == token_hash), None)

    def set_agent_info(self, name, info):
        self.agent_info[name] = info

    def delete_host(self, name):
        self.hosts = [h for h in self.hosts if h["name"] != name]
        return True


@pytest.fixture
def published(monkeypatch):
    sent = []
    monkeypatch.setattr(main_mod, "publish_metric_events", lambda events: sent.extend(events))
    monkeypatch.setattr(main_mod, "_last_ingest", {})
    return sent


def test_user_adds_server_and_agent_reports(client_with, published):
    db = ServersDB()
    client = client_with(db, user=VIEWER)
    r = client.post("/api/servers", json={"name": "My-Laptop"})
    assert r.status_code == 201
    body = r.json()
    assert body["name"] == "my-laptop" and body["owner_id"] == VIEWER["id"] and body["token"].startswith("cpa_")
    # only the hash is stored
    assert db.get_host("my-laptop")["token_hash"] == hashlib.sha256(body["token"].encode()).hexdigest()

    report = {"cpu_percent": 20, "memory_percent": 50, "disk_percent": 60, "network_bytes_per_sec": 1500,
              "agent": "Windows 11 / pc / agent 1.0"}
    ok = client.post("/api/ingest", json=report, headers={"Authorization": f"Bearer {body['token']}"})
    assert ok.status_code == 202 and ok.json() == {"accepted": 4, "host": "my-laptop"}
    assert {e["host"] for e in published} == {"my-laptop"} and len(published) == 4
    assert db.agent_info["my-laptop"] == "Windows 11 / pc / agent 1.0"

    too_fast = client.post("/api/ingest", json=report, headers={"Authorization": f"Bearer {body['token']}"})
    assert too_fast.status_code == 429


def test_ingest_rejects_bad_tokens_and_values(client_with, published):
    db = ServersDB()
    client = client_with(db, user=None)
    report = {"cpu_percent": 20, "memory_percent": 50, "disk_percent": 60}
    assert client.post("/api/ingest", json=report).status_code == 401
    assert client.post("/api/ingest", json=report, headers={"Authorization": "Bearer cpa_nope"}).status_code == 401
    assert client.post("/api/ingest", json={**report, "cpu_percent": 300},
                       headers={"Authorization": "Bearer cpa_nope"}).status_code == 422
    assert published == []


def test_ingest_returns_503_when_kafka_is_down(client_with, monkeypatch):
    db = ServersDB()
    token = client_with(db, user=VIEWER).post("/api/servers", json={"name": "box"}).json()["token"]

    def fail(_events):
        raise RuntimeError("Kafka down")

    monkeypatch.setattr(main_mod, "publish_metric_events", fail)
    monkeypatch.setattr(main_mod, "_last_ingest", {})
    r = client_with(db, user=None).post("/api/ingest", json={"cpu_percent": 1, "memory_percent": 1, "disk_percent": 1},
                                        headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 503


def test_new_token_replaces_old_one(client_with, published):
    db = ServersDB()
    client = client_with(db, user=VIEWER)
    old = client.post("/api/servers", json={"name": "box"}).json()["token"]
    new = client.post("/api/servers/box/token").json()["token"]
    assert new != old
    report = {"cpu_percent": 1, "memory_percent": 1, "disk_percent": 1}
    assert client.post("/api/ingest", json=report, headers={"Authorization": f"Bearer {old}"}).status_code == 401
    assert client.post("/api/ingest", json=report, headers={"Authorization": f"Bearer {new}"}).status_code == 202


def test_server_limits_and_name_conflicts(client_with, monkeypatch):
    monkeypatch.setattr(main_mod, "SERVERS_PER_USER", 1)
    db = ServersDB()
    client = client_with(db, user=VIEWER)
    assert client.post("/api/servers", json={"name": "docker-host"}).status_code == 409   # built-in name
    assert client.post("/api/servers", json={"name": "taken-site"}).status_code == 409    # website name
    assert client.post("/api/servers", json={"name": "bad name!"}).status_code == 422
    assert client.post("/api/servers", json={"name": "one"}).status_code == 201
    assert client.post("/api/servers", json={"name": "two"}).status_code == 409           # limit
    assert client_with(db, user=ADMIN).post("/api/servers", json={"name": "two"}).status_code == 201  # admins: no limit


def test_servers_are_private_to_their_owner(client_with):
    db = ServersDB()
    client_with(db, user=OTHER).post("/api/servers", json={"name": "others-box"})
    viewer = client_with(db, user=VIEWER)
    names = [h["name"] for h in viewer.get("/api/hosts").json()["hosts"]]
    assert names == []    # regular users see only servers they added: no shared docker-host either
    assert viewer.get("/api/status?host=others-box").status_code == 404
    assert viewer.get("/api/metrics/history?metric=cpu_percent&host=others-box").status_code == 404
    viewer.get("/api/metrics/history?metric=cpu_percent")
    assert db.history_only == []
    assert viewer.delete("/api/servers/others-box").status_code == 404
    assert viewer.post("/api/servers/others-box/token").status_code == 404
    # rules can't target someone else's server
    rule = {"name": "r", "metric": "cpu_percent", "host": "others-box", "operator": "above",
            "threshold": 50, "duration_minutes": 1}
    assert viewer.post("/api/rules", json=rule).status_code == 422

    admin = client_with(db, user=ADMIN)
    assert "others-box" in [h["name"] for h in admin.get("/api/hosts").json()["hosts"]]
    assert admin.delete("/api/servers/others-box").status_code == 200


def test_exporter_servers_cannot_be_removed_through_the_user_endpoint(client_with):
    db = ServersDB()
    assert client_with(db, user=ADMIN).delete("/api/servers/docker-host").status_code == 404
    assert datetime.now(timezone.utc)  # keep imports used


def test_new_user_sees_no_servers_but_admin_sees_all(client_with):
    db = ServersDB()
    viewer = client_with(db, user=VIEWER)
    body = viewer.get("/api/status").json()
    assert body["all_hosts"] == [] and body["metrics"] == []
    assert body["message"] == "You haven't added a server yet."
    assert viewer.get("/api/status?host=docker-host").status_code == 404
    assert viewer.get("/api/metrics/history?metric=cpu_percent&host=docker-host").status_code == 404
    viewer.post("/api/servers", json={"name": "mine"})
    assert client_with(db, user=VIEWER).get("/api/status").json()["all_hosts"] == ["mine"]
    assert "docker-host" in client_with(db, user=ADMIN).get("/api/status").json()["all_hosts"]
