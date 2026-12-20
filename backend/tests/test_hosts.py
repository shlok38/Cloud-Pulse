"""Monitored servers: validation, Prometheus targets file, host APIs and per-host status."""

import json
from datetime import timedelta

import pytest
from pydantic import ValidationError

import app.main as main_mod
from app.hosts import targets_document, write_targets_file
from app.models import HostCreate
from tests.test_api import NOW, VIEWER, FakeDB, row

# ---------- validation ----------

@pytest.mark.parametrize("name,address,expected", [
    ("web-1", "192.168.1.20:9100", ("web-1", "192.168.1.20:9100")),
    (" Lab-PC ", "Server1.Local:09100", ("lab-pc", "server1.local:9100")),
    ("a", "host.docker.internal:9101", ("a", "host.docker.internal:9101")),
])
def test_host_create_accepts_and_normalizes(name, address, expected):
    h = HostCreate(name=name, address=address)
    assert (h.name, h.address) == expected


@pytest.mark.parametrize("name,address", [
    ("-web", "10.0.0.1:9100"),            # leading hyphen
    ("web_1", "10.0.0.1:9100"),           # underscore
    ("x" * 33, "10.0.0.1:9100"),          # too long
    ("web", "10.0.0.1"),                  # no port
    ("web", "http://10.0.0.1:9100"),      # scheme
    ("web", "10.0.0.1:9100/metrics"),     # path
    ("web", "10.0.0.1:0"),                # port out of range
    ("web", "10.0.0.1:99999"),
    ("web", "bad host:9100"),             # space
    ("web", ":9100"),                     # no host
])
def test_host_create_rejects(name, address):
    with pytest.raises(ValidationError):
        HostCreate(name=name, address=address)


# ---------- targets file ----------

HOSTS = [
    {"name": "docker-host", "address": "node-exporter:9100", "builtin": True},
    {"name": "web-1", "address": "10.0.0.5:9100", "builtin": False},
    {"name": "db-1", "address": "10.0.0.6:9100", "builtin": False},
]


def test_targets_document_skips_builtin_and_sets_host_label():
    assert targets_document(HOSTS) == [
        {"targets": ["10.0.0.6:9100"], "labels": {"host": "db-1"}},
        {"targets": ["10.0.0.5:9100"], "labels": {"host": "web-1"}},
    ]


def test_write_targets_file(tmp_path):
    path = tmp_path / "targets" / "hosts.json"
    assert write_targets_file(str(path), HOSTS) is True
    assert json.loads(path.read_text()) == targets_document(HOSTS)
    assert write_targets_file("", HOSTS) is False  # disabled


# ---------- APIs ----------

@pytest.fixture
def targets(tmp_path, monkeypatch):
    path = tmp_path / "hosts.json"
    monkeypatch.setattr(main_mod, "settings", main_mod.settings.__class__(
        **{**main_mod.settings.__dict__, "targets_file": str(path), "prometheus_url": ""}))
    return path


def test_admin_adds_and_removes_host(client_with, targets):
    db = FakeDB()
    client = client_with(db)
    r = client.post("/api/admin/hosts", json={"name": "web-1", "address": "10.0.0.5:9100"})
    assert r.status_code == 201 and r.json()["name"] == "web-1"
    assert json.loads(targets.read_text()) == [{"targets": ["10.0.0.5:9100"], "labels": {"host": "web-1"}}]

    assert client.post("/api/admin/hosts", json={"name": "web-1", "address": "10.0.0.9:9100"}).status_code == 409
    assert client.post("/api/admin/hosts", json={"name": "x", "address": "nope"}).status_code == 422

    listed = client.get("/api/hosts").json()["hosts"]
    assert [h["name"] for h in listed] == ["docker-host", "web-1"]
    assert listed[1]["receiving"] is False and listed[1]["scrape"]["health"] == "unknown"

    assert client.delete("/api/admin/hosts/docker-host").status_code == 400  # built-in
    assert client.delete("/api/admin/hosts/nope").status_code == 404
    assert client.delete("/api/admin/hosts/web-1").status_code == 200
    assert json.loads(targets.read_text()) == []


def test_normal_user_cannot_add_host(client_with, targets):
    client = client_with(FakeDB(), user=VIEWER)
    assert client.post("/api/admin/hosts", json={"name": "web-1", "address": "10.0.0.5:9100"}).status_code == 403
    assert client.get("/api/hosts").status_code == 200


def test_status_per_host(client_with):
    web = [{**row("cpu_percent", 95.0), "host": "web-1"}, {**row("memory_percent", 10.0), "host": "web-1"}]
    db = FakeDB(latest=[row("cpu_percent", 10.0), *web])
    db.hosts.append({"id": 2, "name": "web-1", "address": "10.0.0.5:9100", "builtin": False,
                     "created_by": "a", "created_at": NOW, "last_metric_at": NOW})
    client = client_with(db)

    all_hosts = client.get("/api/status").json()
    assert all_hosts["all_hosts"] == ["docker-host", "web-1"]
    summary = {s["host"]: s["overall"] for s in all_hosts["host_summary"]}
    assert summary["web-1"] == "critical"

    one = client.get("/api/status", params={"host": "docker-host"}).json()
    assert one["hosts"] == ["docker-host"]
    assert {m["host"] for m in one["metrics"]} == {"docker-host"}

    assert client.get("/api/status", params={"host": "nope"}).status_code == 404


def test_new_host_without_data_shows_as_unknown(client_with):
    db = FakeDB(latest=[row("cpu_percent", 10.0)])
    db.hosts.append({"id": 2, "name": "lab-pc", "address": "10.0.0.7:9100", "builtin": False,
                     "created_by": "a", "created_at": NOW, "last_metric_at": None})
    data = client_with(db).get("/api/status", params={"host": "lab-pc"}).json()
    assert data["overall"] == "unknown"
    assert all(m["value"] is None for m in data["metrics"])


def test_removed_host_disappears_once_stale(client_with):
    old = {**row("cpu_percent", 10.0), "host": "gone", "collected_at": NOW - timedelta(minutes=10)}
    fresh = {**row("cpu_percent", 10.0), "host": "simulated-host"}
    data = client_with(FakeDB(latest=[row("cpu_percent", 10.0), old, fresh])).get("/api/status").json()
    assert data["all_hosts"] == ["docker-host", "simulated-host"]


def test_history_passes_host_filter(client_with):
    db = FakeDB()
    client_with(db).get("/api/metrics/history", params={"metric": "cpu_percent", "host": "web-1"})
    assert db.history_args[3] == "web-1"
