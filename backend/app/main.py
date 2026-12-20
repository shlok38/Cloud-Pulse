"""CloudPulse REST API.

Access rules:
  public            GET /api/health, GET /api/auth/providers, POST /api/auth/signup|login|logout,
                    GET /api/auth/google/login|callback
  any signed-in     GET /api/auth/me, /api/status, /api/metrics/*, /api/alerts, /api/thresholds,
                    GET/PUT /api/me/settings, GET /api/me/notifications, POST /api/me/notifications/test
  admin only        PUT /api/thresholds/{metric}, everything under /api/admin/*
"""

import hashlib
import json
import logging
import secrets
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal

import jwt
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from psycopg_pool import PoolTimeout

from . import google_oauth
from . import hosts as hosts_mod
from .alerting import classify, overall_health
from .auth import (
    COOKIE_NAME,
    DUMMY_HASH,
    LoginRateLimiter,
    create_token,
    decode_token_claims,
    hash_password,
    issued_before_password_change,
    verify_password,
)
from .config import load_settings
from .db import Database
from .models import (
    METRIC_UNITS,
    AgentReport,
    AgentServerCreate,
    AlertRuleIn,
    ForgotPasswordRequest,
    HostCreate,
    LoginRequest,
    MetricName,
    PasswordChange,
    ProfileUpdate,
    ResetPasswordRequest,
    SettingsUpdate,
    SignupRequest,
    ThresholdUpdate,
    UserUpdate,
    WebsiteCreate,
    check_password_strength,
    internal_url_reason,
    validate_threshold_for_metric,
)
from .notifications import build_password_reset_email, build_test_email

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("cloudpulse.api")
settings = load_settings()
login_limiter = LoginRateLimiter(max_failures=5, window_seconds=300)


def seed_admin(db: Database) -> None:
    """Create the first admin from ADMIN_EMAIL / ADMIN_PASSWORD if that account doesn't exist yet."""
    if not settings.admin_email or not settings.admin_password:
        log.info("ADMIN_EMAIL/ADMIN_PASSWORD not set; no admin account seeded")
        return
    try:
        check_password_strength(settings.admin_password)
    except ValueError as exc:
        log.error("ADMIN_PASSWORD rejected (%s); no admin account seeded", exc)
        return
    created = db.create_user(settings.admin_email, settings.admin_name,
                             hash_password(settings.admin_password), role="admin")
    if created:
        db.add_audit("system", "admin_seeded", f"created admin {settings.admin_email}")
        log.info("Seeded admin account %s", settings.admin_email)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db = Database(settings.database_url, alert_confirm_count=settings.alert_confirm_count,
                  notify_cooldown_minutes=settings.notify_cooldown_minutes, app_base_url=settings.app_base_url)
    db.open()
    if db.init_schema_with_retry(attempts=10, delay=2):
        try:
            seed_admin(db)
        except Exception as exc:  # noqa: BLE001
            log.error("Could not seed admin account: %s", exc)
        try:
            sync_targets(db)
            sync_websites(db)
        except Exception as exc:  # noqa: BLE001
            log.error("Could not write the shared config files: %s", exc)
    app.state.db = db
    app.state.consumer = None
    if settings.start_consumer:
        from .consumer import MetricConsumer  # imported here so tests need no Kafka

        consumer = MetricConsumer(db, settings.kafka_bootstrap_servers,
                                  settings.kafka_topic, settings.kafka_consumer_group,
                                  checks_topic=settings.kafka_checks_topic if settings.websites_file else None)
        consumer.start()
        app.state.consumer = consumer
    app.state.publisher = None
    if settings.start_consumer and settings.start_publisher:
        from .alert_publisher import AlertPublisher  # imported here so tests need no Kafka

        publisher = AlertPublisher(db, settings.kafka_bootstrap_servers, settings.kafka_alerts_topic)
        publisher.start()
        app.state.publisher = publisher
    log.info("Alerts change state after %d matching readings in a row; alert events go to Kafka topic '%s'",
             settings.alert_confirm_count, settings.kafka_alerts_topic)
    log.info("Email alerts %s", f"configured ({settings.smtp_host}:{settings.smtp_port}); sent by the notifier service"
             if settings.email_enabled else "disabled (set SMTP_HOST and SMTP_FROM to enable)")
    log.info("Sign in with Google %s", "enabled" if settings.google_enabled else
             "disabled (set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to enable)")
    yield
    for worker in (app.state.consumer, app.state.publisher):
        if worker:
            worker.stop()
            worker.join(timeout=5)
    db.close()


app = FastAPI(title="CloudPulse API", version="2.0.0", lifespan=lifespan)


# ---------------------------------------------------------------- dependencies

def get_db(request: Request) -> Database:
    return request.app.state.db


def get_current_user(request: Request, db: Database = Depends(get_db)) -> dict:
    token = None
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
    if not token:
        token = request.cookies.get(COOKIE_NAME)
    claims = decode_token_claims(token, settings.jwt_secret) if token else None
    if claims is None:
        raise HTTPException(status_code=401, detail="Please sign in.",
                            headers={"WWW-Authenticate": "Bearer"})
    user_id, issued_at = claims
    user = db.get_user_by_id(user_id)
    if user is None or not user["is_active"]:
        raise HTTPException(status_code=401, detail="Your account is disabled or no longer exists.")
    if issued_before_password_change(issued_at, user.get("password_changed_at")):
        raise HTTPException(status_code=401, detail="Your password was changed. Please sign in again.")
    return user


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required.")
    return user


def consumer_stats(request: Request) -> dict:
    consumer = getattr(request.app.state, "consumer", None)
    if consumer is None:
        return {"running": False, "note": "consumer disabled"}
    return dict(consumer.stats)


def public_user(user: dict) -> dict:
    return {k: v for k, v in user.items() if k != "password_hash"}


def start_session(response: Response, user: dict) -> dict:
    token = create_token(user["id"], settings.jwt_secret, settings.jwt_expire_minutes)
    response.set_cookie(
        COOKIE_NAME, token,
        max_age=settings.jwt_expire_minutes * 60,
        httponly=True,                 # page JavaScript cannot read it
        samesite="strict",             # not sent on requests from other sites
        secure=settings.cookie_secure,  # set COOKIE_SECURE=true when served over HTTPS
        path="/",
    )
    return {"user": public_user(user), "access_token": token, "token_type": "bearer",
            "expires_in": settings.jwt_expire_minutes * 60}


@app.exception_handler(psycopg.Error)
@app.exception_handler(PoolTimeout)
async def database_unavailable(_request: Request, exc: Exception):
    log.warning("Database error: %s", exc)
    return JSONResponse(status_code=503, content={"detail": "Database unavailable. Try again shortly."})


# ---------------------------------------------------------------- public

@app.get("/api/health")
def health(request: Request, db: Database = Depends(get_db)):
    """Health of CloudPulse itself (API, database, Kafka consumer). Always 200."""
    db_up = db.ping()
    kafka = consumer_stats(request)
    ok = db_up and kafka.get("running", False)
    return {
        "status": "ok" if ok else "degraded",
        "database": "up" if db_up else "down",
        "kafka_consumer": kafka,
        "time": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/api/auth/signup", status_code=201)
def signup(body: SignupRequest, response: Response, db: Database = Depends(get_db)):
    if not settings.allow_signup:
        raise HTTPException(status_code=403, detail="Sign-up is disabled. Ask an administrator for an account.")
    user = db.create_user(body.email, body.full_name, hash_password(body.password), role="user")
    if user is None:
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    db.add_audit(user["email"], "signup", "new user account")
    return start_session(response, user)


@app.post("/api/auth/login")
def login(body: LoginRequest, response: Response, db: Database = Depends(get_db)):
    wait = login_limiter.retry_after(body.email)
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many failed attempts. Try again in {wait} seconds.",
                            headers={"Retry-After": str(wait)})
    user = db.get_user_by_email(body.email)
    stored_hash = user["password_hash"] if user and user["password_hash"] else DUMMY_HASH
    password_ok = bool(user and user["password_hash"]) and verify_password(body.password, stored_hash)
    if not user or not user["password_hash"]:
        verify_password(body.password, DUMMY_HASH)  # same timing whether or not the account exists
    if not user or not password_ok:
        login_limiter.record_failure(body.email)
        db.add_audit(body.email[:254], "login_failed", "wrong email or password")
        raise HTTPException(status_code=401, detail="Incorrect email or password.")
    if not user["is_active"]:
        raise HTTPException(status_code=403, detail="This account has been disabled by an administrator.")
    login_limiter.reset(body.email)
    db.touch_login(user["id"])
    db.add_audit(user["email"], "login", "")
    return start_session(response, user)


@app.get("/api/auth/providers")
def auth_providers():
    """Which sign-in options the login page should show."""
    return {"password": True, "google": settings.google_enabled, "signup": settings.allow_signup}


def _safe_next(path: str | None) -> str:
    """Only allow redirects to our own pages (prevents open-redirect abuse)."""
    if path and path.startswith("/") and not path.startswith("//") and "\\" not in path:
        return path
    return "/app"


@app.get("/api/auth/google/login")
def google_login(next: str | None = None):
    if not settings.google_enabled:
        return RedirectResponse(f"{settings.app_base_url}/login?error=google_not_configured", status_code=302)
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    url = google_oauth.build_auth_url(settings.google_client_id, settings.google_redirect_uri, state, nonce)
    response = RedirectResponse(url, status_code=302)
    flow = jwt.encode({"state": state, "nonce": nonce, "next": _safe_next(next),
                       "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
                      settings.jwt_secret, algorithm="HS256")
    # SameSite=Lax (not Strict): the cookie must come back on Google's redirect to our callback.
    response.set_cookie(google_oauth.STATE_COOKIE, flow, max_age=600, httponly=True, samesite="lax",
                        secure=settings.cookie_secure, path="/api/auth/google")
    return response


@app.get("/api/auth/google/callback")
def google_callback(request: Request, code: str | None = None, state: str | None = None,
                    error: str | None = None, db: Database = Depends(get_db)):
    def fail(reason: str, detail: str = "") -> RedirectResponse:
        if detail:
            log.warning("Google sign-in failed (%s): %s", reason, detail)
        resp = RedirectResponse(f"{settings.app_base_url}/login?error={reason}", status_code=302)
        resp.delete_cookie(google_oauth.STATE_COOKIE, path="/api/auth/google")
        return resp

    if not settings.google_enabled:
        return fail("google_not_configured")
    if error:
        return fail("google_cancelled", error)
    try:
        flow = jwt.decode(request.cookies.get(google_oauth.STATE_COOKIE, ""), settings.jwt_secret,
                          algorithms=["HS256"])
    except jwt.PyJWTError:
        return fail("google_state", "missing or expired state cookie")
    if not code or not state or not secrets.compare_digest(state, flow.get("state", "")):
        return fail("google_state", "state mismatch")

    try:
        token = google_oauth.exchange_code(code, settings.google_client_id, settings.google_client_secret,
                                           settings.google_redirect_uri)
        claims = google_oauth.verify_id_token(token, settings.google_client_id)
    except google_oauth.GoogleAuthError as exc:
        return fail("google_failed", str(exc))
    if claims.get("nonce") != flow.get("nonce"):
        return fail("google_failed", "nonce mismatch")
    email = (claims.get("email") or "").strip().lower()
    if not email or not claims.get("email_verified"):
        return fail("google_unverified", "email missing or not verified")

    sub = str(claims["sub"])
    name = (claims.get("name") or email.split("@")[0]).strip()[:100]
    picture = claims.get("picture")
    action = "login_google"
    user = db.get_user_by_google_sub(sub)
    if user is None:
        existing = db.get_user_by_email(email)
        if existing:  # Google verified this email, so it's safe to link it to the existing account
            user = db.link_google(existing["id"], sub, picture)
            db.add_audit(email, "google_linked", "Google account linked to existing user")
        elif not settings.allow_signup:
            return fail("signup_disabled")
        else:
            user = db.create_google_user(email, name, sub, picture)
            action = "signup_google"
            if user is None:
                return fail("google_failed", "could not create account")
    if not user["is_active"]:
        return fail("account_disabled")

    db.touch_login(user["id"])
    db.add_audit(user["email"], action, "")
    response = RedirectResponse(f"{settings.app_base_url}{_safe_next(flow.get('next'))}", status_code=302)
    response.delete_cookie(google_oauth.STATE_COOKIE, path="/api/auth/google")
    start_session(response, user)
    return response


@app.post("/api/auth/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/", samesite="strict", secure=settings.cookie_secure,
                           httponly=True)
    return {"ok": True}


# ---------------------------------------------------------------- signed-in users

@app.get("/api/auth/me")
def me(user: dict = Depends(get_current_user)):
    return public_user(user)


@app.get("/api/me/settings")
def my_settings(user: dict = Depends(get_current_user)):
    return {"email_alerts": user["email_alerts"], "alert_min_severity": user["alert_min_severity"],
            "email": user["email"], "email_enabled": settings.email_enabled,
            "cooldown_minutes": settings.notify_cooldown_minutes}


@app.put("/api/me/settings")
def update_my_settings(body: SettingsUpdate, db: Database = Depends(get_db),
                       user: dict = Depends(get_current_user)):
    updated = db.update_settings(user["id"], body.email_alerts, body.alert_min_severity)
    db.add_audit(user["email"], "settings_updated",
                 f"email_alerts={body.email_alerts}, min_severity={body.alert_min_severity}")
    return {"email_alerts": updated["email_alerts"], "alert_min_severity": updated["alert_min_severity"],
            "email": updated["email"], "email_enabled": settings.email_enabled,
            "cooldown_minutes": settings.notify_cooldown_minutes}


@app.get("/api/me/notifications")
def my_notifications(limit: int = Query(20, ge=1, le=100), db: Database = Depends(get_db),
                     user: dict = Depends(get_current_user)):
    return {"notifications": db.list_user_notifications(user["id"], limit)}


@app.post("/api/me/notifications/test", status_code=202)
def send_test_email(db: Database = Depends(get_db), user: dict = Depends(get_current_user)):
    if not settings.email_enabled:
        raise HTTPException(status_code=503, detail="Email sending is not configured on this server.")
    subject, body = build_test_email(user["full_name"], settings.app_base_url)
    if not db.queue_test_email(user, subject, body):
        raise HTTPException(status_code=429, detail="You can send one test email per minute.")
    return {"queued": True, "to": user["email"]}


# ---------- profile and password ----------

RESET_MINUTES = 30


@app.put("/api/me/profile")
def update_profile(body: ProfileUpdate, db: Database = Depends(get_db), user: dict = Depends(get_current_user)):
    updated = db.update_profile(user["id"], body.full_name)
    db.add_audit(user["email"], "profile_updated", f"name: {user['full_name']} -> {body.full_name}")
    return public_user(updated)


@app.put("/api/me/password")
def change_password(body: PasswordChange, response: Response, db: Database = Depends(get_db),
                    user: dict = Depends(get_current_user)):
    """Change (or, for a Google-only account, set) the password. Signs out other sessions;
    this browser gets a fresh session."""
    current_hash = db.get_password_hash(user["id"])
    if current_hash:
        if not body.current_password or not verify_password(body.current_password, current_hash):
            raise HTTPException(status_code=400, detail="Your current password is incorrect.")
        if verify_password(body.new_password, current_hash):
            raise HTTPException(status_code=400, detail="The new password must be different from the current one.")
    updated = db.set_password(user["id"], hash_password(body.new_password))
    db.add_audit(user["email"], "password_changed", "changed in Settings" if current_hash else "password set")
    return start_session(response, updated)


def _reset_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@app.post("/api/auth/forgot-password", status_code=202)
def forgot_password(body: ForgotPasswordRequest, db: Database = Depends(get_db)):
    """Email a reset link. The answer is the same whether or not the account exists, so this
    can't be used to find out who has an account."""
    if not settings.email_enabled:
        raise HTTPException(status_code=503, detail="Password reset needs email, which isn't configured on "
                                                    "this server. Ask an administrator to reset your password.")
    answer = {"message": "If an account exists for this email, we've sent a link to reset the password. "
                         f"It works for {RESET_MINUTES} minutes."}
    user = db.get_user_by_email(body.email.strip())
    if user is None or not user["is_active"]:
        return answer
    token = secrets.token_urlsafe(32)
    link = f"{settings.app_base_url}/reset-password?token={token}"
    subject, text = build_password_reset_email(full_name=user["full_name"], link=link, minutes=RESET_MINUTES)
    if db.create_password_reset(user, _reset_token_hash(token), RESET_MINUTES, subject, text):
        db.add_audit(user["email"], "password_reset_requested", "")
    return answer


@app.post("/api/auth/reset-password")
def reset_password(body: ResetPasswordRequest, response: Response, db: Database = Depends(get_db)):
    """Set a new password with the token from the email, then sign in."""
    user = db.use_password_reset(_reset_token_hash(body.token), hash_password(body.new_password))
    if user is None:
        raise HTTPException(status_code=400, detail="This reset link is invalid, already used or expired. "
                                                    "Ask for a new one.")
    login_limiter.reset(user["email"])
    db.add_audit(user["email"], "password_reset", "password reset with an email link")
    return start_session(response, user)


# ---------- personal alert rules ----------

RULES_PER_USER = 20


def _check_rule_host(db: Database, body: AlertRuleIn, user: dict) -> None:
    allowed = own_hosts_for(db, user)
    if body.host is not None and (db.get_host(body.host) is None
                                  or (allowed is not None and body.host not in allowed)):
        raise HTTPException(status_code=422, detail=f"Unknown server '{body.host}'. Pick one from the list.")


@app.get("/api/rules")
def list_rules(db: Database = Depends(get_db), user: dict = Depends(get_current_user)):
    return {"rules": db.list_rules(user["id"]), "limit": RULES_PER_USER,
            "cooldown_minutes": settings.notify_cooldown_minutes}


@app.post("/api/rules", status_code=201)
def add_rule(body: AlertRuleIn, db: Database = Depends(get_db), user: dict = Depends(get_current_user)):
    _check_rule_host(db, body, user)
    if db.count_rules(user["id"]) >= RULES_PER_USER:
        raise HTTPException(status_code=409, detail=f"You can have at most {RULES_PER_USER} rules.")
    rule = db.add_rule(user["id"], body.model_dump())
    db.add_audit(user["email"], "rule_added", f"#{rule['id']} {body.name}")
    return rule


@app.put("/api/rules/{rule_id}")
def update_rule(body: AlertRuleIn, rule_id: int = Path(..., ge=1), db: Database = Depends(get_db),
                user: dict = Depends(get_current_user)):
    _check_rule_host(db, body, user)
    rule = db.update_rule(rule_id, user["id"], body.model_dump())
    if rule is None:
        raise HTTPException(status_code=404, detail="Rule not found.")
    return rule


@app.delete("/api/rules/{rule_id}")
def delete_rule(rule_id: int = Path(..., ge=1), db: Database = Depends(get_db),
                user: dict = Depends(get_current_user)):
    if not db.delete_rule(rule_id, user["id"]):
        raise HTTPException(status_code=404, detail="Rule not found.")
    db.add_audit(user["email"], "rule_removed", f"#{rule_id}")
    return {"deleted": rule_id}


def visible_hosts(registered: list[str], latest: list[dict], now: datetime) -> list[str]:
    """Registered servers, plus any other host that is still sending data (e.g. simulated mode).

    A removed server disappears once its data is older than STALE_AFTER_SECONDS.
    """
    fresh = {row["host"] for row in latest
             if (now - row["collected_at"]).total_seconds() <= settings.stale_after_seconds}
    return list(registered) + sorted(fresh - set(registered))


def own_hosts_for(db: Database, user: dict) -> set[str] | None:
    """Servers a user may see: None for admins (everything), else only the servers they added."""
    return None if user["role"] == "admin" else {h["name"] for h in db.list_hosts(user["id"])}


@app.get("/api/status")
def status(host: str | None = Query(None, max_length=64, description="Only this host"),
           db: Database = Depends(get_db), user: dict = Depends(get_current_user)):
    """Health of the MONITORED infrastructure: latest value + level for each metric."""
    now = datetime.now(timezone.utc)
    is_admin = user["role"] == "admin"
    registered = [h["name"] for h in db.list_hosts(None if is_admin else user["id"])]
    latest = [row for row in db.latest_metrics() if is_admin or row["host"] in registered]
    thresholds = {t["metric"]: t for t in db.get_thresholds()}
    # Admins also see unregistered hosts that are still sending (e.g. simulated mode);
    # a regular user sees only the servers they added.
    all_hosts = visible_hosts(registered, latest, now) if is_admin else registered
    if host is not None and host not in all_hosts:
        raise HTTPException(status_code=404, detail=f"Unknown host '{host}'.")
    hosts = [host] if host else all_hosts
    by_key = {(row["host"], row["metric"]): row for row in latest}

    metrics = []
    for host in all_hosts:
        for metric, unit in METRIC_UNITS.items():
            row = by_key.get((host, metric))
            th = thresholds.get(metric)
            if row is None:
                metrics.append({"host": host, "metric": metric, "unit": unit, "value": None,
                                "source": None, "collected_at": None, "age_seconds": None,
                                "stale": True, "level": "unknown",
                                "warning": th["warning"] if th else None,
                                "critical": th["critical"] if th else None})
                continue
            age = (now - row["collected_at"]).total_seconds()
            stale = age > settings.stale_after_seconds
            level = "unknown" if stale or th is None else classify(row["value"], th["warning"],
                                                                   th["critical"])
            metrics.append({**row, "age_seconds": round(age, 1), "stale": stale, "level": level,
                            "warning": th["warning"] if th else None,
                            "critical": th["critical"] if th else None})

    summary = [{"host": h, "overall": overall_health([m["level"] for m in metrics if m["host"] == h])}
               for h in all_hosts]
    metrics = [m for m in metrics if m["host"] in hosts]
    return {
        "overall": overall_health([m["level"] for m in metrics]),
        "hosts": hosts,
        "all_hosts": all_hosts,
        "host_summary": summary,
        "metrics": metrics,
        "stale_after_seconds": settings.stale_after_seconds,
        "message": None if any(m["value"] is not None for m in metrics)
        else ("You haven't added a server yet." if not all_hosts and not is_admin
              else "No metrics received yet. Is the collector (or agent) running?"),
        "generated_at": now.isoformat(),
    }


@app.get("/api/metrics/latest")
def metrics_latest(db: Database = Depends(get_db), user: dict = Depends(get_current_user)):
    allowed = own_hosts_for(db, user)
    return {"metrics": [row for row in db.latest_metrics() if allowed is None or row["host"] in allowed]}


@app.get("/api/metrics/history")
def metrics_history(
    metric: MetricName,
    minutes: int = Query(30, ge=1, le=1440, description="Look-back window in minutes"),
    limit: int = Query(500, ge=1, le=5000),
    host: str | None = Query(None, max_length=64, description="Only this host"),
    db: Database = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    allowed = own_hosts_for(db, user)
    if host is not None and allowed is not None and host not in allowed:
        raise HTTPException(status_code=404, detail=f"Unknown host '{host}'.")
    points = db.history(metric, minutes, limit, host, only=None if allowed is None else sorted(allowed))
    return {"metric": metric, "unit": METRIC_UNITS[metric], "minutes": minutes, "host": host,
            "count": len(points), "points": points}


@app.get("/api/metrics/count")
def metrics_count(db: Database = Depends(get_db), _user: dict = Depends(get_current_user)):
    return {"stored_metrics": db.count_metrics()}


@app.get("/api/alerts")
def alerts(
    status: Literal["active", "resolved", "all"] = "all",
    limit: int = Query(50, ge=1, le=500),
    host: str | None = Query(None, max_length=64, description="Only this host"),
    db: Database = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    viewer = None if user["role"] == "admin" else user["id"]
    rows = db.list_alerts(status, limit, host, viewer_id=viewer)
    return {"status": status, "count": len(rows), "alerts": rows}


# ---------- monitored hosts ----------

def sync_targets(db: Database) -> bool:
    """Rewrite the Prometheus targets file from the hosts table."""
    return hosts_mod.write_targets_file(settings.targets_file, db.list_hosts())


@app.get("/api/hosts")
def list_hosts(db: Database = Depends(get_db), user: dict = Depends(get_current_user)):
    """Servers this user can see, with Prometheus scrape health (exporter servers) and the time
    of their last metric. Regular users get only the servers they added."""
    health = hosts_mod.fetch_scrape_health(settings.prometheus_url)
    now = datetime.now(timezone.utc)
    rows = []
    for h in db.list_hosts(None if user["role"] == "admin" else user["id"]):
        last = h["last_metric_at"]
        rows.append({**h, "mine": h.get("owner_id") == user["id"],
                     "scrape": health.get(h["name"], {"health": "unknown", "last_error": None,
                                                      "last_scrape": None}),
                     "receiving": bool(last) and (now - last).total_seconds() <= settings.stale_after_seconds})
    return {"hosts": rows, "prometheus_reachable": bool(health), "targets_file_enabled": bool(settings.targets_file)}


# ---------- website checks ----------

def sync_websites(db: Database) -> bool:
    """Rewrite the websites file the collector's checker reads."""
    return hosts_mod.write_websites_file(settings.websites_file, db.list_websites())


def _can_see_website(user: dict, site: dict) -> bool:
    return user["role"] == "admin" or site.get("owner_id") == user["id"]


@app.get("/api/websites")
def list_websites(db: Database = Depends(get_db), user: dict = Depends(get_current_user)):
    """Websites with current state (up/down/unknown), last check, 24 h uptime and response time.

    Regular users get their own websites; admins get everyone's (with the owner's email).
    """
    is_admin = user["role"] == "admin"
    now = datetime.now(timezone.utc)
    stale_after = max(settings.stale_after_seconds, 120)  # checks run every 30 s
    rows = []
    for w in db.list_websites(None if is_admin else user["id"]):
        last = w["last_checked_at"]
        if last is None or (now - last).total_seconds() > stale_after:
            state = "unknown"
        elif w["down_alert"]:
            state = "down"
        elif w["last_up"]:
            state = "up"
        else:
            state = "failing"  # failed recently, but not yet N times in a row
        rows.append({**w, "state": state, "mine": w["owner_id"] == user["id"]})
    return {"websites": rows, "enabled": bool(settings.websites_file),
            "limit": None if is_admin else settings.websites_per_user,
            "summary": {s: sum(r["state"] == s for r in rows) for s in ("up", "failing", "down", "unknown")}}


@app.get("/api/websites/{name}/history")
def website_history(name: str = Path(..., max_length=64),
                    minutes: int = Query(60, ge=5, le=1440),
                    db: Database = Depends(get_db), user: dict = Depends(get_current_user)):
    site = db.get_website(name)
    if site is None or not _can_see_website(user, site):
        raise HTTPException(status_code=404, detail="Website not found.")
    points = db.website_history(name, minutes)
    return {"website": name, "minutes": minutes, "count": len(points), "points": points}


@app.post("/api/websites", status_code=201)
def add_website(body: WebsiteCreate, db: Database = Depends(get_db), user: dict = Depends(get_current_user)):
    """Any signed-in user can add a website to check. It belongs to them."""
    if not settings.websites_file:
        raise HTTPException(status_code=503, detail="Website checks are not available: WEBSITES_FILE is not set.")
    is_admin = user["role"] == "admin"
    if not is_admin:
        reason = internal_url_reason(body.url)
        if reason:
            raise HTTPException(status_code=422, detail=f"This URL can't be checked: {reason}.")
        if db.count_websites(user["id"]) >= settings.websites_per_user:
            raise HTTPException(status_code=409, detail=f"You can check at most {settings.websites_per_user} "
                                                        "websites. Remove one to add another.")
    if db.get_host(body.name) is not None:
        raise HTTPException(status_code=409, detail="That name is already used by a monitored server.")
    site = db.add_website(body.name, body.url, user["id"], user["email"])
    if site is None:
        raise HTTPException(status_code=409, detail="That name is already taken, or you already check this URL.")
    if not sync_websites(db):
        db.delete_website(body.name)
        raise HTTPException(status_code=500, detail="Could not update the websites file.")
    db.add_audit(user["email"], "website_added", f"{body.name} ({body.url})")
    return site


@app.delete("/api/websites/{name}")
def remove_website(name: str = Path(..., max_length=64), db: Database = Depends(get_db),
                   user: dict = Depends(get_current_user)):
    """Owners remove their own websites; admins can remove any."""
    site = db.get_website(name)
    if site is None or not _can_see_website(user, site):
        raise HTTPException(status_code=404, detail="Website not found.")
    db.delete_website(name)
    sync_websites(db)
    db.add_audit(user["email"], "website_removed", f"{name} ({site['url']})")
    return {"deleted": name}


@app.post("/api/admin/hosts", status_code=201)
def add_host(body: HostCreate, db: Database = Depends(get_db), admin: dict = Depends(require_admin)):
    if not settings.targets_file:
        raise HTTPException(status_code=503, detail="Adding servers is not available: PROMETHEUS_TARGETS_FILE "
                                                    "is not set for the backend.")
    host = db.add_host(body.name, body.address, admin["email"])
    if host is None:
        raise HTTPException(status_code=409, detail="A server with this name or address already exists.")
    if not sync_targets(db):
        db.delete_host(body.name)
        raise HTTPException(status_code=500, detail="Could not update the Prometheus targets file.")
    db.add_audit(admin["email"], "host_added", f"{body.name} ({body.address})")
    return host


@app.delete("/api/admin/hosts/{name}")
def remove_host(name: str = Path(..., max_length=64), db: Database = Depends(get_db),
                admin: dict = Depends(require_admin)):
    host = db.get_host(name)
    if host is None:
        raise HTTPException(status_code=404, detail="Server not found.")
    if host["builtin"]:
        raise HTTPException(status_code=400, detail="The built-in host is defined in prometheus.yml and "
                                                    "cannot be removed here.")
    db.delete_host(name)
    sync_targets(db)
    db.add_audit(admin["email"], "host_removed", f"{name} ({host['address']})")
    return {"deleted": name}


# ---------- user servers (CloudPulse agent) ----------

SERVERS_PER_USER = 5
INGEST_MIN_INTERVAL = 4.0  # seconds between reports from one server
_last_ingest: dict[str, float] = {}
_ingest_lock = threading.Lock()
_ingest_producer = None


def _agent_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_agent_token() -> str:
    return "cpa_" + secrets.token_urlsafe(32)


def _own_agent_server(db: Database, name: str, user: dict) -> dict:
    host = db.get_host(name)
    if (host is None or host.get("kind") != "agent"
            or (user["role"] != "admin" and host.get("owner_id") != user["id"])):
        raise HTTPException(status_code=404, detail="Server not found.")
    return host


@app.post("/api/servers", status_code=201)
def add_agent_server(body: AgentServerCreate, db: Database = Depends(get_db),
                     user: dict = Depends(get_current_user)):
    """Any user adds their own server. The answer contains the agent token: it is shown only once."""
    if user["role"] != "admin" and db.count_agent_hosts(user["id"]) >= SERVERS_PER_USER:
        raise HTTPException(status_code=409, detail=f"You can add at most {SERVERS_PER_USER} servers. "
                                                    "Remove one to add another.")
    if db.get_website(body.name) is not None:
        raise HTTPException(status_code=409, detail="That name is already used by a website check.")
    token = _new_agent_token()
    host = db.add_agent_host(body.name, user["id"], user["email"], _agent_token_hash(token))
    if host is None:
        raise HTTPException(status_code=409, detail="That server name is already taken. Choose another.")
    db.add_audit(user["email"], "server_added", f"{body.name} (agent)")
    return {**host, "token": token}


@app.post("/api/servers/{name}/token")
def new_agent_token(name: str = Path(..., max_length=64), db: Database = Depends(get_db),
                    user: dict = Depends(get_current_user)):
    """Replace the server's token (the old one stops working at once)."""
    _own_agent_server(db, name, user)
    token = _new_agent_token()
    db.set_agent_token(name, _agent_token_hash(token))
    db.add_audit(user["email"], "server_token_reset", name)
    return {"name": name, "token": token}


@app.delete("/api/servers/{name}")
def remove_agent_server(name: str = Path(..., max_length=64), db: Database = Depends(get_db),
                        user: dict = Depends(get_current_user)):
    _own_agent_server(db, name, user)
    db.delete_host(name)
    db.add_audit(user["email"], "server_removed", f"{name} (agent)")
    return {"deleted": name}


def _get_ingest_producer():
    global _ingest_producer
    if _ingest_producer is None:
        from confluent_kafka import Producer  # imported here so the API tests need no Kafka client
        _ingest_producer = Producer({"bootstrap.servers": settings.kafka_bootstrap_servers, "acks": "all",
                                     "enable.idempotence": True, "message.timeout.ms": 8000})
    return _ingest_producer


def publish_metric_events(events: list[dict]) -> None:
    """Send events to the metrics topic and wait for Kafka to confirm. Raises on failure."""
    producer = _get_ingest_producer()
    failures = []

    def on_delivery(err, _msg):
        if err is not None:
            failures.append(str(err))

    for event in events:
        producer.produce(settings.kafka_topic, key=event["host"].encode(),
                         value=json.dumps(event).encode(), on_delivery=on_delivery)
    remaining = producer.flush(10)
    if remaining or failures:
        raise RuntimeError(failures[0] if failures else "Kafka did not confirm in time")


def agent_events(host: str, report: AgentReport, now: datetime) -> list[dict]:
    """Turn one agent report into normalized metric events (same format as the collector's)."""
    values = {"cpu_percent": report.cpu_percent, "memory_percent": report.memory_percent,
              "disk_percent": report.disk_percent, "network_bytes_per_sec": report.network_bytes_per_sec}
    return [{"event_id": str(uuid.uuid4()), "host": host, "metric": metric, "value": round(value, 3),
             "unit": METRIC_UNITS[metric], "source": "agent", "collected_at": now.isoformat()}
            for metric, value in values.items() if value is not None]


@app.post("/api/ingest", status_code=202)
def ingest(report: AgentReport, request: Request, db: Database = Depends(get_db)):
    """Metrics pushed by cloudpulse_agent.py, authenticated with the server's token (Bearer).

    The backend does not store them directly: it publishes them to the Kafka topic, and the
    normal consumer stores them and checks thresholds and rules, like Prometheus data.
    """
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    host = db.host_for_agent_token(_agent_token_hash(token)) if token.startswith("cpa_") else None
    if host is None:
        raise HTTPException(status_code=401, detail="Unknown or revoked agent token.")
    now_mono = time.monotonic()
    with _ingest_lock:
        if now_mono - _last_ingest.get(host["name"], -INGEST_MIN_INTERVAL) < INGEST_MIN_INTERVAL:
            raise HTTPException(status_code=429, detail="Too many reports: send at most one every 5 seconds.")
        _last_ingest[host["name"]] = now_mono
    events = agent_events(host["name"], report, datetime.now(timezone.utc))
    try:
        publish_metric_events(events)
    except Exception as exc:  # noqa: BLE001 - Kafka down: the agent retries later
        log.warning("Could not publish agent metrics for %s: %s", host["name"], exc)
        raise HTTPException(status_code=503, detail="CloudPulse can't accept metrics right now. "
                                                    "The agent will retry.") from exc
    db.set_agent_info(host["name"], report.agent)
    return {"accepted": len(events), "host": host["name"]}


@app.get("/api/thresholds")
def get_thresholds(db: Database = Depends(get_db), _user: dict = Depends(get_current_user)):
    return {"thresholds": db.get_thresholds()}


# ---------------------------------------------------------------- admin only

@app.put("/api/thresholds/{metric}")
def put_threshold(metric: str, body: ThresholdUpdate, db: Database = Depends(get_db),
                  admin: dict = Depends(require_admin)):
    try:
        validate_threshold_for_metric(metric, body)
    except ValueError as exc:
        status_code = 404 if "unknown metric" in str(exc) else 422
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    row = db.update_threshold(metric, body.warning, body.critical)
    if row is None:
        raise HTTPException(status_code=404, detail=f"No threshold row for '{metric}'")
    db.add_audit(admin["email"], "threshold_updated",
                 f"{metric}: warning={body.warning:g}, critical={body.critical:g}")
    return row


@app.get("/api/admin/users")
def admin_list_users(db: Database = Depends(get_db), _admin: dict = Depends(require_admin)):
    return {"users": db.list_users()}


@app.patch("/api/admin/users/{user_id}")
def admin_update_user(user_id: int, body: UserUpdate, db: Database = Depends(get_db),
                      admin: dict = Depends(require_admin)):
    target = db.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found.")
    removes_admin = target["role"] == "admin" and target["is_active"] and (
        body.role == "user" or body.is_active is False)
    if target["id"] == admin["id"] and removes_admin:
        raise HTTPException(status_code=400,
                            detail="You cannot remove your own admin access or disable your own account.")
    if removes_admin and db.count_active_admins() <= 1:
        raise HTTPException(status_code=400, detail="At least one active administrator must remain.")
    updated = db.update_user(user_id, body.role, body.is_active)
    changes = ", ".join(f"{k}={v}" for k, v in body.model_dump(exclude_none=True).items())
    db.add_audit(admin["email"], "user_updated", f"{target['email']}: {changes}")
    return updated


@app.delete("/api/admin/users/{user_id}")
def admin_delete_user(user_id: int, db: Database = Depends(get_db), admin: dict = Depends(require_admin)):
    target = db.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found.")
    if target["id"] == admin["id"]:
        raise HTTPException(status_code=400, detail="You cannot delete your own account.")
    if target["role"] == "admin" and target["is_active"] and db.count_active_admins() <= 1:
        raise HTTPException(status_code=400, detail="At least one active administrator must remain.")
    db.delete_user(user_id)
    if settings.websites_file:
        sync_websites(db)  # the user's websites were deleted with them (ON DELETE CASCADE)
    db.add_audit(admin["email"], "user_deleted", target["email"])
    return {"ok": True}


@app.get("/api/admin/audit")
def admin_audit(limit: int = Query(100, ge=1, le=1000), db: Database = Depends(get_db),
                _admin: dict = Depends(require_admin)):
    return {"entries": db.list_audit(limit)}


NOTIFIER_STALE_SECONDS = 30


def notifier_status(db: Database) -> dict:
    """Summary of the separate notifier service, from the heartbeat it writes every 5 s."""
    row = db.get_service_status("notifier")
    if row is None:
        return {"running": False, "last_seen": None}
    info = row["info"] or {}
    sender = info.get("sender") or {}
    consumer = info.get("consumer") or {}
    return {
        "running": row["age_seconds"] < NOTIFIER_STALE_SECONDS,
        "last_seen": row["last_seen"],
        "consumer_connected": bool(consumer.get("connected")),
        "events_consumed": consumer.get("events_consumed", 0),
        "sent": sender.get("sent", 0),
        "last_error": sender.get("last_error") or consumer.get("last_error"),
    }


@app.get("/api/admin/system")
def admin_system(request: Request, db: Database = Depends(get_db), _admin: dict = Depends(require_admin)):
    return {
        "database": "up" if db.ping() else "down",
        "kafka_consumer": consumer_stats(request),
        "kafka_topic": settings.kafka_topic,
        "kafka_consumer_group": settings.kafka_consumer_group,
        "alert_publisher": dict(request.app.state.publisher.stats)
        if getattr(request.app.state, "publisher", None) else {"running": False},
        "alerts_topic": settings.kafka_alerts_topic,
        "notifier_consumer_group": settings.notifier_consumer_group,
        "alert_confirm_count": settings.alert_confirm_count,
        "stats": db.system_stats(),
        "signup_enabled": settings.allow_signup,
        "google_enabled": settings.google_enabled,
        "email": {
            "enabled": settings.email_enabled,
            "smtp_host": settings.smtp_host or None,
            "smtp_port": settings.smtp_port,
            "from": settings.smtp_from or None,
            "worker": notifier_status(db),
            "queue": db.notification_stats(),
            "cooldown_minutes": settings.notify_cooldown_minutes,
        },
        "session_minutes": settings.jwt_expire_minutes,
        "time": datetime.now(timezone.utc).isoformat(),
    }
