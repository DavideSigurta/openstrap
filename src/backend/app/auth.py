"""API authentication and selective browser anti-CSRF helpers (defense-in-depth inside Tailscale)."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import time
from typing import Literal

from fastapi import Header, HTTPException, Request, status

SESSION_COOKIE_NAME = "whoop_session"
_SESSION_COOKIE_VERSION = "v1"
_SESSION_KEY_CONTEXT = b"whoop-session-v1"
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass(frozen=True)
class AuthContext:
    method: Literal["bearer", "tailscale", "cookie"]
    user: str | None = None


def _session_signing_key(api_token: str) -> bytes:
    """Derive a domain-separated HMAC key from WHOOP_API_TOKEN without exposing the raw token."""
    return hmac.new(
        api_token.encode("utf-8"),
        _SESSION_KEY_CONTEXT,
        hashlib.sha256,
    ).digest()


def create_session_cookie_value(
    api_token: str,
    ttl_s: int,
    now: int | None = None,
) -> tuple[str, int]:
    """Create a stateless HMAC-SHA256 signed session cookie value and its UTC expiry epoch."""
    if not api_token:
        raise ValueError("api_token must not be empty")
    now_ts = int(time.time()) if now is None else int(now)
    exp = now_ts + max(1, int(ttl_s))
    payload = f"{_SESSION_COOKIE_VERSION}.{exp}"
    sig = hmac.new(
        _session_signing_key(api_token),
        payload.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return f"{payload}.{sig}", exp


def safe_compare(a: str, b: str) -> bool:
    """Constant-time UTF-8 string comparison (avoids TypeError on non-ASCII inputs)."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def verify_session_cookie_value(
    cookie_value: str | None,
    api_token: str,
    now: int | None = None,
) -> bool:
    """Verify HMAC-SHA256 signature (constant-time) and strict expiry (`exp > now`)."""
    if not cookie_value or not api_token:
        return False
    parts = cookie_value.split(".")
    if len(parts) != 3 or parts[0] != _SESSION_COOKIE_VERSION:
        return False
    exp_str, provided_sig = parts[1], parts[2]
    try:
        exp = int(exp_str)
    except ValueError:
        return False

    payload = f"{_SESSION_COOKIE_VERSION}.{exp_str}"
    expected_sig = hmac.new(
        _session_signing_key(api_token),
        payload.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    if not safe_compare(provided_sig, expected_sig):
        return False

    now_ts = int(time.time()) if now is None else int(now)
    return exp > now_ts


def reject_cross_site_if_present(request: Request) -> None:
    """Reject explicitly cross-site browser requests (used on session login endpoint)."""
    sec_fetch_site = request.headers.get("sec-fetch-site")
    if sec_fetch_site is not None and sec_fetch_site.strip().lower() == "cross-site":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-site request forbidden",
        )


def enforce_browser_csrf(request: Request) -> None:
    """Enforce `Sec-Fetch-Site: same-origin` on mutating browser-authenticated requests."""
    if request.method.upper() not in MUTATING_METHODS:
        return
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site != "same-origin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or non-same-origin Sec-Fetch-Site header",
        )


def verify_api_auth(
    request: Request,
    authorization: str | None = Header(default=None),
    tailscale_user_login: str | None = Header(default=None, alias="Tailscale-User-Login"),
) -> AuthContext:
    """Validate Bearer token (iOS/CLI), Tailscale Serve user header, or signed HMAC session cookie."""
    settings = request.app.state.settings

    # 1. Static Bearer token check (primary path for iOS and programmatic clients — exempt from CSRF)
    if authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
        if settings.api_token and safe_compare(provided, settings.api_token):
            return AuthContext(method="bearer", user=None)

    # 2. Optional Tailscale Serve identity header (primary browser Web App path)
    expected_ts_user = settings.allowed_tailscale_user.strip().lower()
    if (
        settings.allow_tailscale_user_header
        and expected_ts_user
        and tailscale_user_login
        and safe_compare(
            tailscale_user_login.strip().lower(),
            expected_ts_user,
        )
    ):
        enforce_browser_csrf(request)
        return AuthContext(method="tailscale", user=tailscale_user_login.strip())

    # 3. Signed HMAC session cookie (browser fallback for local dev / non-Tailscale-header sessions)
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
    if verify_session_cookie_value(cookie_val, settings.api_token):
        enforce_browser_csrf(request)
        return AuthContext(method="cookie", user=None)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized",
        headers={"WWW-Authenticate": "Bearer"},
    )
