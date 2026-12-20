"""Password hashing, session tokens and a simple login rate limiter.

* Passwords are hashed with bcrypt (salted, slow by design).
* A session is a signed JWT (HS256) holding only the user id and expiry.
  The user's role and active flag are re-read from the database on every
  request, so a role change or deactivation takes effect immediately.
* The token is sent as an HttpOnly cookie (browser) or a Bearer header (curl/scripts).
"""

import threading
import time
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

COOKIE_NAME = "cloudpulse_session"
JWT_ALGORITHM = "HS256"
BCRYPT_ROUNDS = 12


def hash_password(password: str, rounds: int = BCRYPT_ROUNDS) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=rounds)).decode("ascii")


def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except (ValueError, TypeError, AttributeError):  # AttributeError: no password (Google-only account)
        return False


# Used when the email does not exist, so a failed login takes the same time
# whether or not the account exists (makes guessing valid emails harder).
DUMMY_HASH = hash_password("cloudpulse-dummy-password")


def create_token(user_id: int, secret: str, expire_minutes: int) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "iat": now, "exp": now + timedelta(minutes=expire_minutes)}
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def decode_token_claims(token: str, secret: str) -> tuple[int, int] | None:
    """Return (user id, issued-at as Unix seconds), or None if the token is invalid or expired."""
    try:
        payload = jwt.decode(token, secret, algorithms=[JWT_ALGORITHM],
                             options={"require": ["exp", "sub", "iat"]})
        return int(payload["sub"]), int(payload["iat"])
    except (jwt.PyJWTError, ValueError, KeyError, TypeError):
        return None


def issued_before_password_change(issued_at: int, password_changed_at: datetime | None) -> bool:
    """True if a session was created before the user's last password change (so it must end).

    JWT times are whole seconds, so a token issued in the same second as the change is kept.
    """
    return password_changed_at is not None and issued_at < int(password_changed_at.timestamp())


def decode_token(token: str, secret: str) -> int | None:
    """Return the user id, or None if the token is invalid, tampered with or expired."""
    try:
        payload = jwt.decode(token, secret, algorithms=[JWT_ALGORITHM], options={"require": ["exp", "sub"]})
        return int(payload["sub"])
    except (jwt.PyJWTError, ValueError, KeyError):
        return None


class LoginRateLimiter:
    """Blocks a key (email) after too many failed logins within a time window. In-memory only."""

    def __init__(self, max_failures: int = 5, window_seconds: int = 300):
        self.max_failures = max_failures
        self.window = window_seconds
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> list[float]:
        stamps = [t for t in self._failures.get(key, []) if now - t < self.window]
        self._failures[key] = stamps
        return stamps

    def retry_after(self, key: str) -> int:
        """Seconds until the key may try again (0 = allowed now)."""
        now = time.monotonic()
        with self._lock:
            stamps = self._recent(key, now)
            if len(stamps) < self.max_failures:
                return 0
            return max(1, int(self.window - (now - stamps[0])))

    def record_failure(self, key: str) -> None:
        with self._lock:
            self._failures.setdefault(key, []).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
