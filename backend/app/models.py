"""Data shapes shared by the Kafka consumer and the REST API."""

import ipaddress
import math
import re
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

# metric name -> unit. Must match collector/collector.py METRIC_UNITS.
METRIC_UNITS: dict[str, str] = {
    "cpu_percent": "percent",
    "memory_percent": "percent",
    "disk_percent": "percent",
    "network_bytes_per_sec": "bytes_per_second",
}

MetricName = Literal["cpu_percent", "memory_percent", "disk_percent", "network_bytes_per_sec"]


class MetricEvent(BaseModel):
    """One message on the Kafka topic."""

    event_id: UUID
    host: str = Field(min_length=1, max_length=255)
    metric: MetricName
    value: float
    unit: str
    source: Literal["prometheus", "simulated", "agent"]
    collected_at: datetime

    @field_validator("value")
    @classmethod
    def value_is_finite_and_non_negative(cls, v: float) -> float:
        if not math.isfinite(v) or v < 0:
            raise ValueError("value must be a finite number >= 0")
        return v

    @field_validator("collected_at")
    @classmethod
    def to_utc(cls, v: datetime) -> datetime:
        # Naive timestamps are assumed to be UTC; everything is stored in UTC.
        return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)

    @model_validator(mode="after")
    def unit_matches_metric(self):
        expected = METRIC_UNITS[self.metric]
        if self.unit != expected:
            raise ValueError(f"unit for {self.metric} must be '{expected}'")
        if expected == "percent" and self.value > 100:
            raise ValueError("percent values must be between 0 and 100")
        return self


class ThresholdUpdate(BaseModel):
    """Body of PUT /api/thresholds/{metric}. Units are the metric's unit (percent or bytes/s)."""

    warning: float = Field(ge=0)
    critical: float = Field(ge=0)

    @model_validator(mode="after")
    def check_values(self):
        if not (math.isfinite(self.warning) and math.isfinite(self.critical)):
            raise ValueError("thresholds must be finite numbers")
        if self.warning >= self.critical:
            raise ValueError("warning must be lower than critical")
        return self


# ---------- Accounts ----------

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _normalize_email(v: str) -> str:
    v = v.strip().lower()
    if len(v) > 254 or not EMAIL_RE.match(v):
        raise ValueError("enter a valid email address")
    return v


def check_password_strength(password: str) -> str:
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    if len(password.encode("utf-8")) > 72:  # bcrypt only uses the first 72 bytes
        raise ValueError("password must be at most 72 bytes")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise ValueError("password must contain at least one letter and one number")
    return password


class SignupRequest(BaseModel):
    full_name: str = Field(min_length=1, max_length=100)
    email: str
    password: str

    @field_validator("full_name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("full name is required")
        return v

    @field_validator("email")
    @classmethod
    def clean_email(cls, v: str) -> str:
        return _normalize_email(v)

    @field_validator("password")
    @classmethod
    def strong_password(cls, v: str) -> str:
        return check_password_strength(v)


class LoginRequest(BaseModel):
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=200)

    @field_validator("email")
    @classmethod
    def lower_email(cls, v: str) -> str:
        return v.strip().lower()


class UserUpdate(BaseModel):
    """Body of PATCH /api/admin/users/{id}. Send only the fields to change."""

    role: Literal["user", "admin"] | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def something_to_change(self):
        if self.role is None and self.is_active is None:
            raise ValueError("provide role and/or is_active")
        return self


class SettingsUpdate(BaseModel):
    """Body of PUT /api/me/settings."""

    email_alerts: bool
    alert_min_severity: Literal["warning", "critical"] = "warning"


class ProfileUpdate(BaseModel):
    """Body of PUT /api/me/profile."""

    full_name: str = Field(min_length=1, max_length=100)

    @field_validator("full_name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("full name is required")
        return v


class PasswordChange(BaseModel):
    """Body of PUT /api/me/password. current_password is required if the account has one."""

    current_password: str | None = Field(default=None, max_length=200)
    new_password: str

    @field_validator("new_password")
    @classmethod
    def strong(cls, v: str) -> str:
        return check_password_strength(v)


class ForgotPasswordRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    new_password: str

    @field_validator("new_password")
    @classmethod
    def strong(cls, v: str) -> str:
        return check_password_strength(v)


class AlertRuleIn(BaseModel):
    """A personal alert rule: email me if <metric> on <host> is above/below <threshold>
    for <duration_minutes>."""

    name: str = Field(min_length=1, max_length=60)
    metric: MetricName
    host: str | None = Field(default=None, max_length=64, description="Server name; empty = any server")
    operator: Literal["above", "below"]
    threshold: float
    duration_minutes: int = Field(ge=0, le=60)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("name is required")
        return v

    @field_validator("host")
    @classmethod
    def clean_host(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None

    @model_validator(mode="after")
    def check_threshold(self):
        if not math.isfinite(self.threshold):
            raise ValueError("threshold must be a number")
        if METRIC_UNITS[self.metric] == "percent" and not 0 <= self.threshold <= 100:
            raise ValueError("percent thresholds must be between 0 and 100")
        if self.threshold < 0:
            raise ValueError("threshold cannot be negative")
        return self


def validate_threshold_for_metric(metric: str, update: ThresholdUpdate) -> None:
    """Extra checks that depend on the metric's unit. Raises ValueError."""
    if metric not in METRIC_UNITS:
        raise ValueError(f"unknown metric '{metric}'")
    if METRIC_UNITS[metric] == "percent" and update.critical > 100:
        raise ValueError("percent thresholds must be between 0 and 100")


# ---------- monitored hosts ----------

HOST_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")
HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")


class HostCreate(BaseModel):
    """A server to monitor: a display name and the address of its Node Exporter."""

    name: str = Field(..., description="Short name, e.g. web-1 (lowercase letters, digits, hyphens)")
    address: str = Field(..., description="Node Exporter host:port, e.g. 192.168.1.20:9100")

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        value = value.strip().lower()
        if not HOST_NAME_RE.match(value):
            raise ValueError("name must be 1-32 characters: lowercase letters, digits and hyphens, "
                             "not starting or ending with a hyphen (e.g. web-1)")
        return value

    @field_validator("address")
    @classmethod
    def check_address(cls, value: str) -> str:
        value = value.strip().lower()
        if "://" in value or "/" in value:
            raise ValueError("enter only host:port, without http:// or a path (e.g. 192.168.1.20:9100)")
        host, sep, port = value.rpartition(":")
        if not sep or not host:
            raise ValueError("address must include the port, e.g. 192.168.1.20:9100 (Node Exporter uses 9100)")
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            raise ValueError("port must be a number from 1 to 65535")
        if len(host) > 253 or not HOSTNAME_RE.match(host):
            raise ValueError("host must be an IPv4 address or a hostname, e.g. 192.168.1.20 or server1.local")
        return f"{host}:{int(port)}"


# ---------- website checks ----------

class WebsiteCreate(BaseModel):
    """A website to check: a short name and an http(s) URL."""

    name: str = Field(..., description="Short name, e.g. my-blog (lowercase letters, digits, hyphens)")
    url: str = Field(..., description="Full URL, e.g. https://example.com")

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        value = value.strip().lower()
        if not HOST_NAME_RE.match(value):
            raise ValueError("name must be 1-32 characters: lowercase letters, digits and hyphens, "
                             "not starting or ending with a hyphen (e.g. my-blog)")
        return value

    @field_validator("url")
    @classmethod
    def check_url(cls, value: str) -> str:
        value = value.strip()
        if len(value) > 2048:
            raise ValueError("URL is too long (max 2048 characters)")
        scheme, sep, rest = value.partition("://")
        if not sep or scheme.lower() not in ("http", "https"):
            raise ValueError("URL must start with http:// or https:// (e.g. https://example.com)")
        host = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if "@" in host:
            raise ValueError("URLs with a username or password are not allowed")
        hostname, _, port = host.rpartition(":") if host.count(":") == 1 else (host, "", "")
        if port and (not port.isdigit() or not 1 <= int(port) <= 65535):
            raise ValueError("port must be a number from 1 to 65535")
        if not hostname or not HOSTNAME_RE.match(hostname.lower()):
            raise ValueError("URL must contain a valid domain or IPv4 address")
        if any(c.isspace() for c in value):
            raise ValueError("URL must not contain spaces")
        return f"{scheme.lower()}://{rest}"


def internal_url_reason(url: str) -> str | None:
    """Why a URL points at an internal address, or None if it looks public.

    Regular users may only check public websites, so they cannot use the checker to probe
    CloudPulse's own containers (postgres, kafka, backend...) or the local network. The check
    is on the address as typed: a public name whose DNS points at a private IP is not caught,
    which is acceptable for this demo but not a complete SSRF defence.
    """
    rest = url.partition("://")[2]
    host = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    hostname = host.rpartition(":")[0] if host.count(":") == 1 else host
    hostname = hostname.lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            return "private, loopback and local-network IP addresses are not allowed"
        return None
    if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal")):
        return "local hostnames are not allowed"
    if "." not in hostname:
        return "use a full domain name such as example.com (internal service names are not allowed)"
    return None


class WebsiteCheckEvent(BaseModel):
    """One message on the Kafka topic cloudpulse.checks (produced by the collector)."""

    event_id: UUID
    website: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=1, max_length=2048)
    up: bool
    status_code: int | None = Field(default=None, ge=100, le=599)
    response_ms: float | None = Field(default=None, ge=0)
    error: str | None = Field(default=None, max_length=300)
    checked_at: datetime

    @field_validator("checked_at")
    @classmethod
    def to_utc(cls, v: datetime) -> datetime:
        return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)


# ---------- user servers (CloudPulse agent) ----------

class AgentServerCreate(BaseModel):
    """Body of POST /api/servers: a name for the user's own server."""

    name: str = Field(..., description="Short name, e.g. my-laptop (lowercase letters, digits, hyphens)")

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        value = value.strip().lower()
        if not HOST_NAME_RE.match(value):
            raise ValueError("name must be 1-32 characters: lowercase letters, digits and hyphens, "
                             "not starting or ending with a hyphen (e.g. my-laptop)")
        return value


class AgentReport(BaseModel):
    """Body of POST /api/ingest, sent by cloudpulse_agent.py every few seconds."""

    cpu_percent: float = Field(ge=0, le=100)
    memory_percent: float = Field(ge=0, le=100)
    disk_percent: float = Field(ge=0, le=100)
    network_bytes_per_sec: float | None = Field(default=None, ge=0, le=1e12)
    agent: str | None = Field(default=None, max_length=200, description="e.g. 'Windows 11 / my-pc / agent 1.0'")
