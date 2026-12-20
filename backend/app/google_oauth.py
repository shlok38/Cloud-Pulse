"""Sign in with Google (OAuth 2.0 authorization-code flow + OpenID Connect).

1. /api/auth/google/login redirects the browser to Google with a random `state` and `nonce`
   (also stored in a short-lived signed cookie).
2. Google sends the browser back to /api/auth/google/callback?code=...&state=...
3. The backend checks `state`, exchanges the code for tokens at Google's token endpoint, and
   verifies the ID token's signature, issuer, audience and expiry with Google's public keys
   (google-auth library), then checks the nonce and that the email is verified.
"""

from urllib.parse import urlencode

import requests
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
STATE_COOKIE = "cloudpulse_oauth"


class GoogleAuthError(Exception):
    """Raised for any failure talking to Google or validating its response."""


def build_auth_url(client_id: str, redirect_uri: str, state: str, nonce: str) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "prompt": "select_account",
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def exchange_code(code: str, client_id: str, client_secret: str, redirect_uri: str) -> str:
    """Trade the one-time authorization code for an ID token (JWT string)."""
    try:
        resp = requests.post(TOKEN_URL, timeout=10, data={
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        })
    except requests.RequestException as exc:
        raise GoogleAuthError(f"cannot reach Google: {exc}") from exc
    if resp.status_code != 200:
        raise GoogleAuthError(f"token exchange failed (HTTP {resp.status_code}): {resp.text[:200]}")
    token = resp.json().get("id_token")
    if not token:
        raise GoogleAuthError("Google did not return an ID token")
    return token


def verify_id_token(token: str, client_id: str) -> dict:
    """Verify signature, issuer, audience and expiry. Returns the token's claims."""
    try:
        return id_token.verify_oauth2_token(token, google_requests.Request(), audience=client_id)
    except Exception as exc:  # google-auth raises ValueError / TransportError subclasses
        raise GoogleAuthError(f"invalid ID token: {exc}") from exc
