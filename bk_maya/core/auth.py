"""OAuth2 PKCE authentication for the Blendkit Maya plugin.

Mirrors the Blendkit addon flow: the local ``blenderkit-client`` Go process
owns the OAuth callback on ``http://localhost:{port}/consumer/exchange/`` and
delivers tokens back through ``/report`` as a ``login`` task. This module
just generates the PKCE pair, hands the verifier to the client, opens the
browser, and waits for the login task on a callback.

Tokens are persisted in the OS credential vault (Windows Credential Manager,
macOS Keychain, or Linux Secret Service) via :mod:`bk_maya.core.secret_store`,
falling back to a permission-restricted file only where no vault is available.
They survive Maya restarts.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import random
import secrets
import string
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from collections.abc import Callable
from typing import Any

from . import client_lib, global_vars, secret_store

log = logging.getLogger(__name__)

# How early before expiry to start considering a token stale (seconds).
_REFRESH_RESERVE = 3 * 24 * 3600  # 3 days, mirrors Blender addon

# Name under which the token bundle is stored in the OS credential vault.
_SECRET_NAME = "tokens"  # noqa: S105 - a vault key name, not a credential

# -------------------------------------------------------------------------
# Token storage
# -------------------------------------------------------------------------


def _legacy_token_file() -> str:
    """Path of the pre-vault plaintext token file (migrated then deleted)."""
    if sys.platform == "win32":
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        ctypes.windll.shell32.SHGetFolderPathW(None, 0x0005, None, 0, buf)
        docs = buf.value
    elif sys.platform == "darwin":
        docs = os.path.expanduser("~/Library/Preferences/Autodesk/maya")
    else:
        docs = os.path.expanduser("~/maya")
    return os.path.join(docs, "maya", "blendkit_auth.json")


def _migrate_legacy_file() -> dict[str, Any]:
    """Import tokens from the old plaintext file into the secure vault, once.

    Returns the migrated token dict (possibly empty). The plaintext file is
    deleted after a successful import so the secret no longer lives on disk.
    """
    path = _legacy_token_file()
    try:
        with open(path, encoding="utf-8") as fh:
            tokens = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        return {}
    if secret_store.set_secret(_SECRET_NAME, json.dumps(tokens)):
        try:
            os.remove(path)
        except OSError:
            pass
        log.info("Migrated Blendkit tokens from plaintext file into the OS credential vault.")
    return tokens


_tokens: dict[str, Any] = {}
_tokens_lock = threading.Lock()

# Seconds between checks of the Blender add-on's login while logged out here.
_BLENDER_CHECK_INTERVAL = 30.0
_blender_checked_at = -_BLENDER_CHECK_INTERVAL
# Access token this session logged out of; never re-imported from Blender.
_logged_out_token = ""


def blender_preferences_path(global_dir: str = "") -> str:
    """The Blender add-on's persistent preferences file, which holds its login."""
    root = global_dir or os.path.join(os.path.expanduser("~"), "blenderkit_data")
    return os.path.join(root, "config", "preferences.json")


def load_blender_tokens(path: str = "", now: float | None = None) -> dict[str, Any]:
    """Return a login stored by the Blender add-on as a token dict, or ``{}``.

    Args:
        path: Preferences file; defaults to :func:`blender_preferences_path`.
        now: Current time (seconds since the epoch), for tests.

    Returns:
        ``access_token``, ``refresh_token`` and ``expires_at``, or an empty dict
        when there is no usable login (missing, malformed or expired without a
        refresh token).
    """
    path = path or blender_preferences_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    access = data.get("api_key")
    refresh = data.get("api_key_refresh") or ""
    timeout = data.get("api_key_timeout") or 0
    if not access or not isinstance(access, str) or not isinstance(refresh, str):
        return {}
    if not isinstance(timeout, (int, float)):
        return {}
    now = time.time() if now is None else now
    if timeout and timeout < now and not refresh:
        return {}
    return {"access_token": access, "refresh_token": refresh, "expires_at": float(timeout)}


def _import_blender_login() -> dict[str, Any]:
    """Adopt the Blender add-on's login while none is stored here (throttled)."""
    global _blender_checked_at
    now = time.monotonic()
    if now - _blender_checked_at < _BLENDER_CHECK_INTERVAL:
        return {}
    _blender_checked_at = now
    tokens = load_blender_tokens()
    if not tokens or tokens["access_token"] == _logged_out_token:
        return {}
    log.info("Using the Blendkit login stored by the Blender add-on.")
    return tokens


def _load_tokens() -> dict[str, Any]:
    global _tokens
    with _tokens_lock:
        if _tokens:
            return dict(_tokens)
        raw = secret_store.get_secret(_SECRET_NAME)
        if raw:
            try:
                loaded = json.loads(raw)
                _tokens = loaded if isinstance(loaded, dict) else {}
            except json.JSONDecodeError:
                _tokens = {}
        else:
            # First run after upgrade: pull any tokens from the old file.
            _tokens = _migrate_legacy_file()
        if not _tokens:
            # Not logged in here: share a login made in the Blender add-on.
            _tokens = _import_blender_login()
        return dict(_tokens)


def _save_tokens(tokens: dict[str, Any]) -> None:
    global _tokens
    with _tokens_lock:
        _tokens = dict(tokens)
        secret_store.set_secret(_SECRET_NAME, json.dumps(_tokens))


def _clear_tokens() -> None:
    global _tokens
    with _tokens_lock:
        _tokens = {}
        secret_store.delete_secret(_SECRET_NAME)
        # Best-effort: also remove any leftover legacy plaintext file.
        try:
            os.remove(_legacy_token_file())
        except OSError:
            pass


# -------------------------------------------------------------------------
# PKCE
# -------------------------------------------------------------------------


def system_id(global_dir: str = "") -> str:
    """Machine id the Client persisted, as the Blender add-on reports it."""
    root = global_dir or os.path.join(os.path.expanduser("~"), "blenderkit_data")
    for path in (os.path.join(root, "client", "system_id"), os.path.join(root, "system_id")):
        try:
            with open(path, encoding="utf-8") as fh:
                value = fh.read().strip()
        except OSError:
            continue
        if value.isdigit():
            return value
    return str(uuid.getnode())


def authorize_url(server: str, port: str, state: str, challenge: str, machine_id: str, *, signup: bool = False) -> str:
    """Browser URL starting the OAuth2 PKCE login (or sign-up) flow."""
    redirect = f"http://localhost:{port}/consumer/exchange/"
    path = (
        f"/o/authorize?client_id={client_lib.OAUTH_CLIENT_ID}&response_type=code&state={state}"
        f"&redirect_uri={redirect}&code_challenge={challenge}"
        f"&code_challenge_method=S256&system_id={machine_id}"
    )
    server = server.rstrip("/")
    if signup:
        return f"{server}/accounts/register/?next={urllib.parse.quote(path)}"
    return server + path


def _generate_pkce_pair() -> tuple[str, str]:
    rand = random.SystemRandom()
    verifier = "".join(rand.choices(string.ascii_letters + string.digits, k=128))
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


# -------------------------------------------------------------------------
# Login task plumbing
# -------------------------------------------------------------------------

_login_event = threading.Event()
_login_error: str = ""
_last_auth_error = ""

# Refresh suppression so concurrent get_api_key() calls only fire one /refresh.
_refresh_inflight = False
_refresh_lock = threading.Lock()
_refresh_started_at = 0.0
_refresh_retry_after = 0.0
_refresh_retry_count = 0
_REFRESH_REQUEST_TIMEOUT = 60.0

# Cached numeric id of the logged-in user (for "My assets only" search).
# Populated asynchronously from a ``profiles/get_user_profile`` client task and
# cleared on every login and logout.
_user_id: int | None = None
_user_id_lock = threading.Lock()

# Listeners notified (on the GUI/poller thread) once the profile id is cached.
_profile_listeners: list[Callable[[], None]] = []

# Listeners notified (on the GUI/poller thread) after a *fresh* login completes
# (i.e. a transition from logged-out to logged-in, not a token refresh). Used
# by open UI such as the asset bar to refresh itself.
_login_listeners: list[Callable[[], None]] = []
_auth_error_listeners: list[Callable[[str], None]] = []


def _invalidate_user_id() -> None:
    global _user_id
    with _user_id_lock:
        _user_id = None


def _on_login_task(result: dict[str, Any], status: str, message: str) -> None:
    """Callback registered with the client for every ``login`` task."""
    global _login_error, _last_auth_error, _refresh_inflight, _refresh_started_at
    global _refresh_retry_after, _refresh_retry_count
    if status == "finished" and result.get("access_token"):
        # Distinguish a fresh login from a routine token refresh so we only
        # poke the UI when the logged-in state actually changes.
        was_logged_in = is_logged_in()
        tokens = {
            "access_token": result["access_token"],
            "refresh_token": result.get("refresh_token", ""),
            "expires_in": result.get("expires_in", 3600),
            "expires_at": time.time() + int(result.get("expires_in", 3600)),
        }
        _save_tokens(tokens)
        _invalidate_user_id()
        _last_auth_error = ""
        with _refresh_lock:
            _refresh_inflight = False
            _refresh_started_at = 0.0
            _refresh_retry_after = 0.0
            _refresh_retry_count = 0
        # Eagerly fetch the profile so "My assets only" works on first use.
        fetch_profile()
        # Trigger the asset bar (and any other UI) to refresh on fresh login.
        if not was_logged_in:
            _notify_login_listeners()
        log.info("Blendkit tokens received from client.")
    elif result.get("refresh_error") is True:
        with _refresh_lock:
            if not _refresh_inflight:
                return
            _refresh_inflight = False
            _refresh_started_at = 0.0
        if result.get("reauth_required") is True or str(result.get("error_code", "")).lower() == "invalid_grant":
            _clear_tokens()
            _invalidate_user_id()
            with _refresh_lock:
                _refresh_retry_after = 0.0
                _refresh_retry_count = 0
            _last_auth_error = "Your Blendkit login expired. Please log in again."
            _notify_auth_error(_last_auth_error)
        else:
            _schedule_refresh_retry()
            if result.get("retryable") is True or not result.get("refresh_error"):
                log.warning("Could not refresh Blendkit login; retry scheduled: %s", message)
            else:
                log.warning(
                    "Could not refresh Blendkit login; credentials preserved, retry deferred: %s",
                    message,
                )
        return
    elif _refresh_inflight:
        with _refresh_lock:
            _refresh_inflight = False
            _refresh_started_at = 0.0
        _schedule_refresh_retry()
        log.warning("Could not refresh Blendkit login; retry scheduled: %s", message)
        return
    else:
        _login_error = message or "Login failed"
        log.error("Login task failed: %s", _login_error)

    with _refresh_lock:
        _refresh_inflight = False
    _login_event.set()


# Register the login callback once on import so refreshes happening before
# any explicit login() call are still persisted.
client_lib.set_login_callback(_on_login_task)


def _on_profile_task(result: dict[str, Any], status: str, message: str) -> None:
    """Callback for the client's ``profiles/get_user_profile`` task.

    Caches the logged-in user's numeric id and notifies any listeners so the
    UI can refresh a pending "My assets only" search. Runs on the poller
    (GUI) thread.
    """
    global _user_id
    if status != "finished":
        log.warning("Could not load user profile: %s", message or "unknown error")
        return

    user = result.get("user") if isinstance(result, dict) else None
    uid = user.get("id") if isinstance(user, dict) else None
    if uid is None:
        log.warning("User profile response had no user id.")
        return

    with _user_id_lock:
        _user_id = int(uid)
    log.debug("Cached user id %s for 'My assets only' filter.", _user_id)

    for cb in _profile_listeners:
        try:
            cb()
        except Exception:
            log.exception("Profile listener raised")


client_lib.set_profile_callback(_on_profile_task)


def _on_logout_task(task: dict[str, Any]) -> None:
    """Another app sharing the Client (e.g. Blender) logged out: follow it."""
    if task.get("status") not in ("finished", "error") or not is_logged_in():
        return
    global _logged_out_token
    _logged_out_token = _load_tokens().get("access_token", "")
    _clear_tokens()
    _invalidate_user_id()
    try:
        from . import bookmarks

        bookmarks.clear()
    except Exception:
        log.debug("Could not clear bookmarks on shared logout", exc_info=True)
    log.info("Logged out of Blendkit by another application sharing the Client.")
    _notify_login_listeners()


client_lib.add_task_listener("oauth2/logout", _on_logout_task)


# -------------------------------------------------------------------------
# Public API
# -------------------------------------------------------------------------


def is_logged_in() -> bool:
    return bool(_load_tokens().get("access_token"))


def add_profile_listener(cb: Callable[[], None]) -> None:
    """Register *cb* to be called (on the poller thread) when the user profile
    id becomes available. Used by the UI to refresh a "My assets only" search.
    """
    if cb not in _profile_listeners:
        _profile_listeners.append(cb)


def add_login_listener(cb: Callable[[], None]) -> None:
    """Register *cb* to run (on the poller thread) after a fresh login
    completes, so open UI (e.g. the asset bar) can refresh itself.
    """
    if cb not in _login_listeners:
        _login_listeners.append(cb)


def add_auth_error_listener(cb: Callable[[str], None]) -> None:
    if cb not in _auth_error_listeners:
        _auth_error_listeners.append(cb)


def remove_auth_error_listener(cb: Callable[[str], None]) -> None:
    try:
        _auth_error_listeners.remove(cb)
    except ValueError:
        pass


def _notify_auth_error(message: str) -> None:
    for cb in tuple(_auth_error_listeners):
        try:
            cb(message)
        except Exception:
            log.exception("Auth error listener raised")


def last_auth_error() -> str:
    return _last_auth_error


def remove_login_listener(cb: Callable[[], None]) -> None:
    """Unregister a callback previously added with :func:`add_login_listener`."""
    try:
        _login_listeners.remove(cb)
    except ValueError:
        pass


def _notify_login_listeners() -> None:
    for cb in tuple(_login_listeners):
        try:
            cb()
        except Exception:
            log.exception("Login listener raised")


def _schedule_refresh_retry() -> None:
    global _refresh_started_at, _refresh_retry_after, _refresh_retry_count
    with _refresh_lock:
        _refresh_started_at = 0.0
        delay = min(30 * (2 ** min(_refresh_retry_count, 10)), 15 * 60)
        _refresh_retry_count += 1
        _refresh_retry_after = time.monotonic() + delay


def fetch_profile() -> None:
    """Trigger an async profile fetch via the client (no-op if not logged in).

    The result arrives on the report poller as a ``profiles/get_user_profile``
    task handled by ``_on_profile_task``.
    """
    api_key = get_api_key()
    if not api_key:
        return
    try:
        client_lib.ensure_running()
        client_lib.get_user_profile(api_key)
    except Exception as exc:
        log.warning("Could not request user profile: %s", exc)


def get_user_id() -> int | None:
    """Return the cached logged-in user's numeric id, or ``None``.

    Non-blocking: if the id is not cached yet it triggers an async fetch and
    returns ``None`` for now. The "My assets only" filter applies once the
    profile arrives (listeners re-run the search).
    """
    with _user_id_lock:
        if _user_id is not None:
            return _user_id
    fetch_profile()
    return None


def get_api_key() -> str:
    """Return the cached access token. Triggers a background refresh if the
    token is within ``_REFRESH_RESERVE`` seconds of expiry, but never blocks.
    """
    tokens = _load_tokens()
    access = tokens.get("access_token", "")
    refresh = tokens.get("refresh_token", "")
    if not access:
        return ""

    expires_at = float(tokens.get("expires_at", 0))
    if refresh and time.time() + _REFRESH_RESERVE >= expires_at:
        _request_refresh(refresh, access)

    return access


def _request_refresh(refresh: str, old_api_key: str) -> None:
    """Fire-and-forget refresh via the client (deduped)."""
    global _refresh_inflight, _refresh_started_at, _refresh_retry_after, _refresh_retry_count
    timed_out = False
    with _refresh_lock:
        now = time.monotonic()
        if _refresh_inflight:
            if now - _refresh_started_at < _REFRESH_REQUEST_TIMEOUT:
                return
            _refresh_inflight = False
            _refresh_started_at = 0.0
            delay = min(30 * (2 ** min(_refresh_retry_count, 10)), 15 * 60)
            _refresh_retry_count += 1
            _refresh_retry_after = now + delay
            timed_out = True
        if not timed_out:
            if now < _refresh_retry_after:
                return
            _refresh_inflight = True
            _refresh_started_at = now
    if timed_out:
        log.warning("Token refresh timed out; retry scheduled.")
        return
    try:
        client_lib.ensure_running()
        client_lib.refresh_token(refresh, old_api_key)
        log.info("Token refresh requested via client.")
    except Exception as exc:
        with _refresh_lock:
            _refresh_inflight = False
            _refresh_started_at = 0.0
        _schedule_refresh_retry()
        log.warning("Token refresh request failed: %s", exc)


def login(timeout: float = 180.0, *, signup: bool = False) -> bool:
    """Open the browser OAuth flow. Blocks until the client reports a login
    task or *timeout* elapses. Returns True on success. With *signup* the
    browser opens Blendkit's registration page first.
    """
    global _login_error, _last_auth_error
    _last_auth_error = ""

    client_lib.ensure_running()
    port = client_lib._active_port
    if not port:
        log.error("Client not running; cannot start login.")
        return False

    verifier, challenge = _generate_pkce_pair()
    state = secrets.token_urlsafe(16)

    try:
        client_lib.send_oauth_verification_data(verifier, state)
    except Exception as exc:
        log.error("Failed to send PKCE verifier to client: %s", exc)
        return False

    from . import prefs as _prefs_mod

    machine_id = system_id(_prefs_mod.prefs.global_dir_resolved())
    auth_url = authorize_url(global_vars.SERVER, port, state, challenge, machine_id, signup=signup)

    _login_event.clear()
    _login_error = ""
    log.info("Opening browser for Blendkit login (callback on port %s)…", port)
    webbrowser.open_new_tab(auth_url)

    if not _login_event.wait(timeout=timeout):
        log.error("Login timed out after %s seconds.", timeout)
        return False

    if _login_error:
        return False
    return is_logged_in()


def logout() -> None:
    """Revoke tokens on the server and clear local storage."""
    global _last_auth_error, _refresh_inflight, _refresh_started_at
    global _refresh_retry_after, _refresh_retry_count
    global _logged_out_token
    tokens = _load_tokens()
    refresh = tokens.get("refresh_token", "")
    access = tokens.get("access_token", "")
    _logged_out_token = access
    if refresh:
        try:
            client_lib.ensure_running()
            client_lib.oauth2_logout(refresh, access)
        except Exception as exc:
            log.warning("Client-side logout failed: %s", exc)
    _clear_tokens()
    _invalidate_user_id()
    _last_auth_error = ""
    with _refresh_lock:
        _refresh_inflight = False
        _refresh_started_at = 0.0
        _refresh_retry_after = 0.0
        _refresh_retry_count = 0
    try:
        from . import bookmarks

        bookmarks.clear()
    except Exception:
        log.debug("Could not clear bookmarks on logout", exc_info=True)
    log.info("Logged out.")
