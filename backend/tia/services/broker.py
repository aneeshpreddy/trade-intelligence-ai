"""Zerodha (Kite Connect) as the data source for NSE instruments: credentials, the daily login, and which
provider serves India right now.

Credentials (API key and secret) and the day's access token live in the macOS Keychain (`tia.secrets`),
never in settings, the database or logs, and the API never returns them. When Zerodha is chosen but the
session is missing or expired, India falls back to Yahoo until the next login.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets as pysecrets
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from tia.config import Settings, load_settings
from tia.providers.kite import (
    KiteClient,
    KiteError,
    KitePermissionError,
    KiteProvider,
    KiteSessionExpired,
    login_url,
    token_expiry,
)
from tia.secrets import store

log = logging.getLogger(__name__)

KEY, SECRET, SESSION = "zerodha.api_key", "zerodha.api_secret", "zerodha.session"
CREDENTIAL = re.compile(r"^[A-Za-z0-9]{6,64}$")
REQUEST_TOKEN = re.compile(r"^[A-Za-z0-9]{6,128}$")
LOGIN_WINDOW = timedelta(minutes=10)

_lock = threading.Lock()
_pending: tuple[str, datetime] | None = None  # (state, started_at) of the login in progress
_provider: tuple[tuple[str, str], KiteProvider] | None = None
_transport: httpx.BaseTransport | None = None  # tests inject a fake Kite
last_error: str | None = None


def redirect_url() -> str:
    return f"http://127.0.0.1:{os.environ.get('TIA_PORT', '8000')}/api/broker/zerodha/callback"


def set_transport(t: httpx.BaseTransport | None) -> None:
    global _transport, _provider
    _transport, _provider = t, None


@dataclass
class ZerodhaStatus:
    configured: bool
    api_key_hint: str | None
    logged_in: bool
    user_id: str | None
    login_at: str | None
    expires_at: str | None
    redirect_url: str
    in_use: bool  # chosen in settings and logged in: NSE data comes from Zerodha
    last_error: str | None


def _session(now: datetime) -> dict[str, Any] | None:
    raw = store().get(SESSION)
    if not raw:
        return None
    try:
        s = json.loads(raw)
        if datetime.fromisoformat(s["expires_at"]) <= now:
            return None
        return dict(s)
    except (ValueError, KeyError, TypeError):
        return None


def status(now: datetime | None = None, settings: Settings | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    settings = settings or load_settings()
    key = store().get(KEY)
    sess = _session(now)
    return asdict(ZerodhaStatus(
        configured=bool(key and store().get(SECRET)), api_key_hint=f"…{key[-4:]}" if key else None,
        logged_in=sess is not None, user_id=sess.get("user_id") if sess else None,
        login_at=sess.get("login_at") if sess else None, expires_at=sess.get("expires_at") if sess else None,
        redirect_url=redirect_url(), in_use=settings.broker.india_data == "ZERODHA" and sess is not None,
        last_error=last_error,
    ))


def set_credentials(api_key: str, api_secret: str) -> None:
    if not CREDENTIAL.match(api_key) or not CREDENTIAL.match(api_secret):
        raise ValueError("The API key and secret are letters and digits, as shown in the Kite developer console")
    global _provider
    with _lock:
        store().set(KEY, api_key)
        store().set(SECRET, api_secret)
        store().delete(SESSION)  # a session belongs to one key
        _provider = None


def clear() -> None:
    global _provider, _pending, last_error
    with _lock:
        for name in (KEY, SECRET, SESSION):
            store().delete(name)
        _provider, _pending, last_error = None, None, None


def start_login(now: datetime | None = None) -> str:
    """The Kite login URL for this app; the callback must come back within 10 minutes with the same state."""
    global _pending
    key = store().get(KEY)
    if not key or not store().get(SECRET):
        raise ValueError("Save your Kite Connect API key and secret first")
    state = pysecrets.token_urlsafe(16)
    _pending = (state, now or datetime.now(UTC))
    return login_url(key, state)


def complete_login(request_token: str, state: str | None, now: datetime | None = None) -> str:
    """Exchange the request token for the day's access token. Returns the Zerodha user id."""
    global _pending, _provider, last_error
    now = now or datetime.now(UTC)
    pending = _pending
    if pending is None or now - pending[1] > LOGIN_WINDOW:
        raise ValueError("No login in progress: start it from the app (Settings → Zerodha → Log in)")
    if state is not None and not pysecrets.compare_digest(state, pending[0]):
        raise ValueError("This login was not started by the app")
    if not REQUEST_TOKEN.match(request_token):
        raise ValueError("Invalid request token")
    key, secret = store().get(KEY), store().get(SECRET)
    if not key or not secret:
        raise ValueError("Save your Kite Connect API key and secret first")
    client = KiteClient(key, transport=_transport)
    data = client.create_session(request_token, secret)
    user_id = str(data.get("user_id") or "")
    sess = {"access_token": data["access_token"], "user_id": user_id, "login_at": now.isoformat(),
            "expires_at": token_expiry(now).isoformat()}
    with _lock:
        store().set(SESSION, json.dumps(sess))
        _pending, _provider, last_error = None, None, None
    log.info("Zerodha login completed")  # never log the token
    return user_id


def _expired() -> None:
    global _provider, last_error
    with _lock:
        store().delete(SESSION)
        _provider = None
        last_error = "Zerodha session expired or was revoked: log in again"


def kite_provider(now: datetime | None = None) -> KiteProvider | None:
    """A provider for the current Zerodha session, whatever the data-source setting; None if not logged in."""
    global _provider
    now = now or datetime.now(UTC)
    key, sess = store().get(KEY), _session(now)
    if not key or sess is None:
        return None
    ident = (key, sess["access_token"])
    with _lock:
        if _provider is None or _provider[0] != ident:
            client = KiteClient(key, sess["access_token"], transport=_transport, on_expired=_expired)
            _provider = (ident, KiteProvider(client))
        return _provider[1]


def active_provider(now: datetime | None = None, settings: Settings | None = None) -> KiteProvider | None:
    """The provider for NSE data when Zerodha is chosen in settings and logged in; else None (use Yahoo)."""
    settings = settings or load_settings()
    if settings.broker.india_data != "ZERODHA":
        return None
    return kite_provider(now)


def test_connection(now: datetime | None = None) -> dict[str, Any]:
    """Check that the session works and the key has market data: a NIFTY quote and a day of 5m candles."""
    global last_error
    now = now or datetime.now(UTC)
    p = kite_provider(now)
    if p is None:
        return {"ok": False, "message": "Not logged in to Zerodha"}
    try:
        p.client.profile()
        q = p.client.quote(["NSE:NIFTY 50"]).get("NSE:NIFTY 50") or {}
        frame, _ = p.fetch("NIFTY", "NSE", "IN", "5m", since=now - timedelta(days=4), now=now)
    except KitePermissionError as e:
        last_error = str(e)
        return {"ok": False, "message": f"{e}. Market data needs the paid Kite Connect plan; the free Personal "
                                        "plan has no quotes or historical candles."}
    except KiteSessionExpired as e:
        return {"ok": False, "message": str(e)}
    except KiteError as e:
        last_error = str(e)
        return {"ok": False, "message": str(e)}
    last_error = None
    return {"ok": True, "message": f"Connected. NIFTY {q.get('last_price', '—')}; {len(frame)} recent 5-minute bars.",
            "nifty": q.get("last_price"), "bars": len(frame)}
