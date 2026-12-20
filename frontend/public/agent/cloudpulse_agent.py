#!/usr/bin/env python3
"""CloudPulse agent: sends this computer's CPU, memory, disk and network usage to CloudPulse.

Works on Linux, Windows and macOS. Needs Python 3.8+ and psutil:

    pip install psutil
    python cloudpulse_agent.py --url https://your-cloudpulse-site --token cpa_...

The token comes from "My servers" in CloudPulse. You can also set it in the environment
instead of on the command line: CLOUDPULSE_URL=... CLOUDPULSE_TOKEN=...

Every 10 seconds the agent sends one small JSON report over HTTPS to <url>/api/ingest.
It only sends the four numbers below plus the OS name and computer name; it never receives
commands and needs no open ports. Stop it with Ctrl+C.
"""

import argparse
import json
import os
import platform
import socket
import sys
import time
import urllib.error
import urllib.request

VERSION = "1.0"
DEFAULT_INTERVAL = 10


def normalize_url(url: str) -> str:
    """'https://site/' -> 'https://site'. Raises ValueError if it isn't an http(s) URL."""
    url = (url or "").strip().rstrip("/")
    if not url.startswith(("http://", "https://")) or len(url.split("://", 1)[1]) == 0:
        raise ValueError("the URL must start with http:// or https://, e.g. https://cloudpulse.example.com")
    return url


def disk_path() -> str:
    """The main disk: C:\\ on Windows, / elsewhere."""
    if os.name == "nt":
        return os.environ.get("SystemDrive", "C:") + "\\"
    return "/"


def agent_description() -> str:
    """e.g. 'Windows 11 / my-pc / agent 1.0' (sent so you can recognise the machine)."""
    system = f"{platform.system()} {platform.release()}".strip()
    return f"{system} / {socket.gethostname()} / agent {VERSION}"[:200]


class NetworkRate:
    """Bytes per second (sent + received) between two readings of the network counters."""

    def __init__(self):
        self.last_total = None
        self.last_time = None

    def update(self, total_bytes: int, now: float):
        rate = None
        if self.last_total is not None and now > self.last_time and total_bytes >= self.last_total:
            rate = (total_bytes - self.last_total) / (now - self.last_time)
        self.last_total, self.last_time = total_bytes, now
        return rate


def clamp_percent(value: float) -> float:
    return round(min(100.0, max(0.0, float(value))), 2)


def build_report(cpu: float, memory: float, disk: float, network, description: str) -> dict:
    report = {"cpu_percent": clamp_percent(cpu), "memory_percent": clamp_percent(memory),
              "disk_percent": clamp_percent(disk), "agent": description}
    if network is not None:
        report["network_bytes_per_sec"] = round(max(0.0, network), 1)
    return report


def read_report(psutil, network: NetworkRate, description: str) -> dict:
    counters = psutil.net_io_counters()
    rate = network.update(counters.bytes_sent + counters.bytes_recv, time.monotonic())
    return build_report(
        cpu=psutil.cpu_percent(interval=None),          # average since the previous call
        memory=psutil.virtual_memory().percent,
        disk=psutil.disk_usage(disk_path()).percent,
        network=rate,
        description=description,
    )


def send(url: str, token: str, report: dict, timeout: float = 10.0):
    """POST the report. Returns (HTTP status, message)."""
    request = urllib.request.Request(
        url + "/api/ingest",
        data=json.dumps(report).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}",
                 "User-Agent": f"cloudpulse-agent/{VERSION}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, "ok"
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail", "")
        except (ValueError, AttributeError):
            detail = ""
        return exc.code, str(detail) or exc.reason


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Send this computer's metrics to CloudPulse.")
    parser.add_argument("--url", default=os.environ.get("CLOUDPULSE_URL", ""),
                        help="your CloudPulse address, e.g. https://cloudpulse.example.com")
    parser.add_argument("--token", default=os.environ.get("CLOUDPULSE_TOKEN", ""),
                        help="the server token from 'My servers' (starts with cpa_)")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL,
                        help=f"seconds between reports (default {DEFAULT_INTERVAL}, minimum 5)")
    parser.add_argument("--once", action="store_true", help="send one report and exit (for testing)")
    args = parser.parse_args(argv)

    try:
        url = normalize_url(args.url)
    except ValueError as exc:
        parser.error(str(exc))
    if not args.token.startswith("cpa_"):
        parser.error("give the token from 'My servers' with --token (it starts with cpa_)")
    interval = max(5.0, args.interval)

    try:
        import psutil
    except ImportError:
        print("psutil is missing. Install it with:  pip install psutil   (or: py -m pip install psutil)")
        return 1

    description = agent_description()
    network = NetworkRate()
    psutil.cpu_percent(interval=None)   # first call starts the CPU measurement
    read_report(psutil, network, description)
    time.sleep(1)
    print(f"CloudPulse agent {VERSION}: sending metrics of '{socket.gethostname()}' to {url} "
          f"every {interval:g} s. Press Ctrl+C to stop.")

    backoff = interval
    while True:
        report = read_report(psutil, network, description)
        try:
            status, message = send(url, args.token, report)
        except (urllib.error.URLError, OSError) as exc:
            status, message = 0, f"cannot reach {url}: {getattr(exc, 'reason', exc)}"

        stamp = time.strftime("%H:%M:%S")
        if status == 202:
            print(f"{stamp} sent  CPU {report['cpu_percent']:5.1f} %  memory {report['memory_percent']:5.1f} %  "
                  f"disk {report['disk_percent']:5.1f} %")
            backoff = interval
        elif status in (401, 403):
            print(f"{stamp} the token was rejected ({message}). Copy a new token from 'My servers'.")
            return 2
        elif status == 422:
            print(f"{stamp} CloudPulse rejected the report: {message}")
        else:
            backoff = min(60.0, backoff * 2)
            print(f"{stamp} not sent ({status or 'no connection'}: {message}); retrying in {backoff:g} s")

        if args.once:
            return 0 if status == 202 else 1
        try:
            time.sleep(backoff if status not in (202, 422, 429) else interval)
        except KeyboardInterrupt:
            print("Stopped.")
            return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Stopped.")
        sys.exit(0)
