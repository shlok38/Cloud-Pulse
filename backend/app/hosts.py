"""Monitored servers: the Prometheus targets file and Prometheus scrape health.

Adding a server = one row in the `hosts` table + one entry in a JSON targets file that
Prometheus watches (file_sd_configs in prometheus/prometheus.yml). Prometheus re-reads the
file every 10 s, scrapes the new Node Exporter with label host=<name>, and the collector's
`... by (host)` queries pick it up automatically. Nothing needs to restart.
"""

import json
import logging
import os
import tempfile
from pathlib import Path

import requests

log = logging.getLogger("cloudpulse.hosts")


def targets_document(hosts: list[dict]) -> list[dict]:
    """Prometheus file_sd format. Built-in hosts are already in prometheus.yml, and agent
    servers push their metrics instead of being scraped, so both are skipped."""
    return [{"targets": [h["address"]], "labels": {"host": h["name"]}}
            for h in sorted(hosts, key=lambda h: h["name"])
            if not h.get("builtin") and h.get("kind", "exporter") == "exporter" and h.get("address")]


def write_json_file(path: str, document) -> bool:
    """Atomically replace a JSON file (readers never see a half-written file)."""
    if not path:
        return False
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-", suffix=".part")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(document, fh, indent=2)
        os.chmod(tmp, 0o644)  # Prometheus / the collector run as other users and must read it
        os.replace(tmp, target)
        return True
    except OSError as exc:
        log.error("Could not write %s: %s", path, exc)
        return False


def write_targets_file(path: str, hosts: list[dict]) -> bool:
    """Prometheus targets file for the monitored servers."""
    return write_json_file(path, targets_document(hosts))


def write_websites_file(path: str, websites: list[dict]) -> bool:
    """Website list for the collector's checker: [{"name", "url"}]."""
    return write_json_file(path, [{"name": w["name"], "url": w["url"]}
                                  for w in sorted(websites, key=lambda w: w["name"])])


def fetch_scrape_health(prometheus_url: str, timeout: float = 2.0) -> dict[str, dict]:
    """{host: {"health": "up"|"down"|"unknown", "last_error": str|None, "last_scrape": iso}}.

    Best effort: returns {} if Prometheus can't be reached, so the hosts page still works.
    """
    if not prometheus_url:
        return {}
    try:
        resp = requests.get(f"{prometheus_url.rstrip('/')}/api/v1/targets", params={"state": "active"},
                            timeout=timeout)
        resp.raise_for_status()
        targets = resp.json().get("data", {}).get("activeTargets", [])
    except (requests.RequestException, ValueError) as exc:
        log.warning("Could not read Prometheus targets: %s", exc)
        return {}
    health: dict[str, dict] = {}
    for t in targets:
        labels = t.get("labels") or {}
        if labels.get("job") != "node" or not labels.get("host"):
            continue
        health[labels["host"]] = {
            "health": t.get("health", "unknown"),
            "last_error": t.get("lastError") or None,
            "last_scrape": t.get("lastScrape"),
        }
    return health
