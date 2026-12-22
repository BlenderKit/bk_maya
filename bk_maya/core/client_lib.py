"""Blendkit-Client process integration.

Mirrors the architecture used by the Blendkit addon's ``client_lib.py``:
the addon never talks to ``blendkit.com`` directly for search /
thumbnail / download work.  Instead it spawns a local Go process
(``blenderkit-client``) and talks to it over loopback HTTP.

The client:
  * fetches search results from the Blendkit API,
  * downloads all thumbnails (rate-limited, 6 concurrent),
  * writes them into a caller-supplied ``tempdir``,
  * reports task progress through a polling ``/report`` endpoint.

This module owns:
  * launching / probing the client process,
  * port discovery,
  * the ``/blender/asset_search`` POST,
  * the ``/report`` poll,
  * a task-id → callback registry used by ``ui.asset_bar`` to deliver
    search results and thumbnail paths back to the GUI thread.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any

from . import global_vars
from . import prefs as _prefs_mod

log = logging.getLogger(__name__)

# ── Versions / constants ─────────────────────────────────────────────────────

DEFAULT_CLIENT_VERSION = global_vars.CLIENT_VERSION
"""Last-resort client version used only when none can be discovered on disk.

Normally the exact ``vX.Y.Z`` is read from ``client/RESOLVED_VERSION`` (baked in
at build time from the newest patch of the pinned minor series — bk_client
auto-bumps the patch on each merge). In a plain source checkout that file is
absent, so we scan for the newest ``vX.Y.Z`` folder that ships a binary for the
current platform (see ``_detect_client_version``) and only fall back to the
minor pin (``global_vars.CLIENT_VERSION``) when nothing is on disk yet."""

_client_version_cache: str | None = None

# Same ordering as the Blender addon; these are also the redirect_uri ports
# whitelisted by the OAuth app, so we cannot pick arbitrary ones.
CLIENT_PORTS: tuple[str, ...] = (
    "62485",
    "65425",
    "55428",
    "49452",
    "35452",
    "25152",
    "5152",
    "1234",
)

ADDON_VERSION = "3.20.0"
"""Maya plugin version (X.Y.Z). Kept in sync with ``blender_manifest.toml``
so the Go client logs/reports the same version string as the Blender addon
would."""

ADDON_BUILD = "260517"
"""Date stamp (YYMMDD) used as the 4th version segment passed to the client."""

SOFTWARE_NAME = "Maya"

OAUTH_CLIENT_ID = "IdFRwa3SGA8eMpzhRVFMg5Ts8sPK93xBjif93x0F"
"""OAuth client id baked into the Go client; reused here for URL building."""

ACTIVE_POLL_MS = 200
IDLE_POLL_MS = 1000
IDLE_AFTER_POLLS = 25
"""The GUI-thread poller slows to IDLE_POLL_MS after this many empty polls."""

POLL_CONNECT_TIMEOUT = 0.20
POLL_READ_TIMEOUT = 0.50
REQUEST_TIMEOUT = 5.0

# ── Module state ─────────────────────────────────────────────────────────────

_state_lock = threading.Lock()
_process: subprocess.Popen | None = None
_active_port: str = CLIENT_PORTS[0]
_app_id: int = os.getpid()

# Index into CLIENT_PORTS for the next spawn. Rotated when the client keeps
# exiting on the current port (e.g. it is occupied by another program) so we
# abandon a dead port instead of retrying it every startup.
_port_index: int = 0

# Consecutive /report failures — used by the report poller to trigger an
# auto-respawn (mirrors Blender's CLIENT_FAILED_REPORTS counter).
_failed_reports: int = 0
_RESPAWN_AFTER_FAILURES = 10

# When the client binary is missing (or a spawn fails because of it), latch the
# reason so the report poller and ``ensure_running`` stop hammering Maya's GUI
# thread with connect / rebuild / respawn attempts. Cleared on a successful
# start or an explicit user-initiated retry (see ``reset_availability``).
_unavailable_reason: str | None = None

# True once a client is known reachable (freshly spawned or reused). The report
# poller only issues its blocking ``/report`` HTTP call while this holds, so a
# missing or not-yet-started client never freezes the UI thread.
_have_client: bool = False

# Installed binary copy, populated lazily by ``_binary_path`` so a read-only
# addon directory still works (Microsoft Store Maya, sandboxed installs).
_use_inplace_client: bool = False


# ── Path helpers ─────────────────────────────────────────────────────────────


def _addon_root() -> str:
    """Return the directory that contains the ``client/`` binaries folder.

    In the source checkout this is the workspace root; in the installed
    addon it is the parent of ``bk_maya/``.  The packaged addon ships a
    ``client/v<version>/`` directory; the source checkout builds into the
    ``bk_client`` submodule instead (see ``_client_binaries_root``).
    """
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _binary_name() -> str:
    """Match ``decide_client_binary_name`` from the Blender addon."""
    os_name = platform.system().lower()
    if os_name == "darwin":
        os_name = "macos"

    arch = platform.machine().lower()
    if arch == "amd64":
        arch = "x86_64"
    elif arch == "aarch64":
        arch = "arm64"

    name = f"bk_client-{os_name}-{arch}"
    if os_name == "windows":
        name += ".exe"
    return name


def _client_binaries_root() -> str:
    """Directory that holds the ``vX.Y.Z/`` client-binary folders.

    Two layouts are supported:
      * packaged add-on: ``<addon_root>/client``            (dev.py copies the
        binaries here at build time)
      * source checkout: ``<addon_root>/bk_client/client``  (the ``bk_client``
        submodule, where the Go sources and any local dev build live)

    The packaged path is preferred when present; otherwise we fall back to the
    submodule so a plain ``git clone --recursive`` works for developers.
    """
    root = _addon_root()
    packaged = os.path.join(root, "client")
    if os.path.isdir(packaged):
        return packaged
    return os.path.join(root, "bk_client", "client")


def _parse_version(name: str) -> tuple[int, ...] | None:
    """Parse a ``vX.Y.Z`` folder name into a comparable tuple, or ``None``."""
    if not name.startswith("v"):
        return None
    try:
        return tuple(int(part) for part in name[1:].split("."))
    except ValueError:
        return None


def _detect_client_version() -> str:
    """Return the exact bundled client version, e.g. ``v1.11.3``.

    Resolution order (first hit wins, cached for the process lifetime):

    1. ``client/RESOLVED_VERSION`` — baked in at build time from the exact
       ``vX.Y.Z`` GitHub release that was bundled. bk_client auto-bumps the
       patch on each merge, so the build pins only the minor series
       (``global_vars.CLIENT_VERSION``) and records the resolved patch here.
    2. Newest ``vX.Y.Z`` folder that ships a binary for the current platform —
       covers a source checkout / dev build where no RESOLVED_VERSION exists.
    3. The submodule's ``client/VERSION`` file (fresh checkout, before a build).
    4. ``global_vars.CLIENT_VERSION`` (the minor pin) as a last resort.
    """
    global _client_version_cache
    if _client_version_cache is not None:
        return _client_version_cache

    binaries_root = _client_binaries_root()

    # 1. RESOLVED_VERSION baked in at build time (authoritative for packaged
    #    add-ons). Tolerate a value with or without the leading ``v``.
    try:
        with open(os.path.join(binaries_root, "RESOLVED_VERSION"), encoding="utf-8") as fh:
            resolved = fh.read().strip()
        if resolved:
            _client_version_cache = resolved if resolved.startswith("v") else f"v{resolved}"
            return _client_version_cache
    except OSError:
        pass

    # 2. Source checkout / dev build: newest vX.Y.Z folder with a platform binary.
    binary = _binary_name()
    best: tuple[tuple[int, ...], str] | None = None
    try:
        for entry in os.listdir(binaries_root):
            parsed = _parse_version(entry)
            if parsed is None:
                continue
            if not os.path.isfile(os.path.join(binaries_root, entry, binary)):
                continue
            if best is None or parsed > best[0]:
                best = (parsed, entry)
    except OSError:
        best = None

    if best is not None:
        _client_version_cache = best[1]
    else:
        # 3. No binary folder yet — read the VERSION file next to the Go sources.
        try:
            with open(os.path.join(binaries_root, "VERSION"), encoding="utf-8") as fh:
                _client_version_cache = f"v{fh.read().strip()}"
        except OSError:
            # 4. Nothing on disk — fall back to the minor pin.
            _client_version_cache = DEFAULT_CLIENT_VERSION
    return _client_version_cache


def _client_version() -> str:
    """Exact bundled client version string, e.g. ``v1.11.3``."""
    return _detect_client_version()


def _api_version() -> str:
    """Client HTTP API version prefix, e.g. ``v1.11`` (major.minor).

    Derived from the minor pin (``global_vars.CLIENT_VERSION``) rather than the
    resolved patch: non-breaking client changes bump only the patch and keep the
    same ``/vX.Y`` API path. Stays tolerant of a full ``vX.Y.Z`` pin too.
    """
    parts = global_vars.CLIENT_VERSION.split(".")
    if len(parts) >= 3:
        return ".".join(parts[:2])
    return global_vars.CLIENT_VERSION


def _inplace_binary_path() -> str:
    """Binary shipped inside the addon (``<root>/client/vX.Y.Z/<name>`` or the
    submodule equivalent in a source checkout)."""
    return os.path.join(_client_binaries_root(), _client_version(), _binary_name())


def _installed_binary_dir() -> str:
    """User-writable install location, mirrors Blender's
    ``<global_dir>/client/bin/vX.Y.Z/``.
    """
    return os.path.join(
        _prefs_mod.prefs.global_dir_resolved(),
        "client",
        "bin",
        _client_version(),
    )


def _installed_binary_path() -> str:
    return os.path.join(_installed_binary_dir(), _binary_name())


def _client_source_dir() -> str:
    """Go client source directory (``bk_client/client`` in a source checkout)."""
    return _client_binaries_root()


def _go_target() -> tuple[str, str]:
    """Return (GOOS, GOARCH) for the current platform."""
    sys_os = platform.system().lower()
    goos = "darwin" if sys_os == "darwin" else sys_os  # windows | linux | darwin
    arch = platform.machine().lower()
    goarch = {"amd64": "amd64", "x86_64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(arch, arch)
    return goos, goarch


def _sources_newer_than(binary_path: str) -> bool:
    if not os.path.isfile(binary_path):
        return True
    bin_mtime = os.path.getmtime(binary_path)
    src_dir = _client_source_dir()
    for root, _dirs, files in os.walk(src_dir):
        # skip prebuilt binary version folders
        if os.path.basename(root).startswith("v"):
            continue
        for f in files:
            if f.endswith((".go", ".mod", ".sum")):  # noqa: SIM102
                if os.path.getmtime(os.path.join(root, f)) > bin_mtime:
                    return True
    return False


def _maybe_dev_build() -> None:
    """If ``BLENDKIT_DEV=1``, rebuild the in-addon binary from source
    when any ``.go`` / ``go.mod`` / ``go.sum`` file is newer than it.

    Mirrors what ``bk_maya/dev.py build`` does, but only for the current
    platform and only when needed. The output overwrites the bundled
    binary under ``client/vX.Y.Z/<name>`` so the normal install/copy path
    picks it up.
    """
    if os.environ.get("BLENDKIT_DEV", "0") != "1":
        return

    binary_path = _inplace_binary_path()
    if not _sources_newer_than(binary_path):
        return

    src_dir = _client_source_dir()
    version_file = os.path.join(src_dir, "VERSION")
    try:
        with open(version_file, encoding="utf-8") as fh:
            version = fh.read().strip()
    except OSError:
        version = _client_version().lstrip("v")

    goos, goarch = _go_target()
    env = {**os.environ, "GOOS": goos, "GOARCH": goarch, "CGO_ENABLED": "0"}
    ldflags = f"-X main.ClientVersion={version}"

    os.makedirs(os.path.dirname(binary_path), exist_ok=True)
    log.info("BLENDKIT_DEV=1: building client (%s/%s) → %s", goos, goarch, binary_path)
    try:
        proc = subprocess.run(  # noqa: PLW1510
            ["go", "build", "-o", binary_path, "-ldflags", ldflags, "."],
            env=env,
            cwd=src_dir,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        log.error("BLENDKIT_DEV=1 but `go` is not on PATH; skipping rebuild.")
        return
    if proc.returncode != 0:
        log.error("Client build failed (rc=%s):\n%s", proc.returncode, proc.stderr)
        return
    # Invalidate the installed copy so _ensure_client_binary_installed re-copies.
    installed = _installed_binary_path()
    try:
        if os.path.isfile(installed):
            os.remove(installed)
    except OSError:
        pass
    log.info("Client rebuilt OK.")


def _ensure_client_binary_installed() -> str:
    """Resolve the binary to launch, copying to the user's global dir only when needed.

    Order (mirrors ``ensure_running``: run an existing client, then start, then
    copy as a last resort):

    1. Prefer an **already-installed** copy at ``dst`` and start it as-is — never
       overwrite it, so a client another Maya session is currently executing
       from that path is not clobbered.
    2. Only when no installed copy exists do we copy the in-addon binary to
       ``dst`` (first run). Dev rebuilds still refresh because
       ``_maybe_dev_build`` removes the stale ``dst`` before we get here.
    3. Fall back to the in-addon copy (``_use_inplace_client = True``) if the
       copy fails — e.g. when the addon lives on a read-only volume.
    """
    global _use_inplace_client

    _maybe_dev_build()

    src = _inplace_binary_path()
    dst = _installed_binary_path()

    # 1. An installed copy already exists — start it without touching it.
    if not _use_inplace_client and os.path.isfile(dst):
        return dst

    if not os.path.isfile(src):
        raise FileNotFoundError(f"Blendkit client binary not found at {src}. Run bk_maya/dev.py to build it.")

    if _use_inplace_client:
        return src

    # 2. No installed copy yet — install it (first run), then run from there.
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        if sys.platform != "win32":
            os.chmod(dst, 0o755)  # noqa: S103  # nosec B103 - exec bit required on the client binary
        log.info("Installed Blendkit client to %s", dst)
        return dst
    except OSError as exc:
        # 3. Read-only global dir (Microsoft Store / sandboxed Maya): run in place.
        log.warning(
            "Could not install client to %s (%s); using in-addon copy.",
            dst,
            exc,
        )
        _use_inplace_client = True
        return src


def _binary_path() -> str:
    """Back-compat alias; returns the path that would actually be spawned."""
    try:
        return _ensure_client_binary_installed()
    except FileNotFoundError:
        return _inplace_binary_path()


def _log_path() -> str:
    # Mirror the Blender addon: <global_dir>/client/default.log
    log_dir = os.path.join(_prefs_mod.prefs.global_dir_resolved(), "client")
    os.makedirs(log_dir, exist_ok=True)
    return os.path.join(log_dir, "default.log")


# ── URL helpers ──────────────────────────────────────────────────────────────


def get_base_url(port: str | None = None) -> str:
    return f"http://127.0.0.1:{port or _active_port}/{_api_version()}"


def get_app_id() -> int:
    return _app_id


# ── HTTP helpers ─────────────────────────────────────────────────────────────

# Set by every request that will produce report tasks; the poller then polls
# at full speed again (see ``poll_interval_ms``).
_activity = False


def consume_activity() -> bool:
    """Return whether a request was sent since the last call, and reset it."""
    global _activity
    active, _activity = _activity, False
    return active


def poll_interval_ms(idle_polls: int) -> int:
    """Report poll interval after *idle_polls* consecutive polls without tasks."""
    return IDLE_POLL_MS if idle_polls >= IDLE_AFTER_POLLS else ACTIVE_POLL_MS


TOKEN_HEADER = "Blendkit-Client-Token"  # noqa: S105


def token_paths(port: str | int | None) -> list[str]:
    """Files in which the Client on *port* may store its token, in the order to try.

    Mirrors ``tokenFilePaths`` in bk_client/client/access_token.go.
    """
    if sys.platform == "win32":
        data_dir = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        temp_dir = os.environ.get("TEMP")
    else:
        data_dir = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
        temp_dir = os.environ.get("TMPDIR" if sys.platform == "darwin" else "XDG_RUNTIME_DIR")
    return [os.path.join(d, "blendkit_client", "tokens", str(port)) for d in (data_dir, temp_dir) if d]


def token_headers(port: str | int | None) -> dict[str, str]:
    """Header with which the Client on *port* accepts requests.

    The token changes when the Client restarts, so it is read for each request.
    """
    for path in token_paths(port):
        try:
            with open(path, encoding="utf-8") as file:
                return {TOKEN_HEADER: file.read()}
        except OSError:
            continue
    return {}


def _http_request(
    method: str,
    url: str,
    body: dict | None = None,
    *,
    connect_timeout: float = REQUEST_TIMEOUT,
    read_timeout: float = REQUEST_TIMEOUT,
) -> Any:
    """Minimal JSON-in / JSON-out HTTP call. Returns parsed JSON or None."""
    data = None
    headers = {"Accept": "application/json", **token_headers(urllib.parse.urlsplit(url).port)}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    if method == "POST" and not url.endswith("/report"):
        global _activity
        _activity = True
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    # urllib doesn't separate connect/read timeouts; use the larger of the two.
    with urllib.request.urlopen(req, timeout=max(connect_timeout, read_timeout)) as resp:
        raw = resp.read()
        if not raw:
            return None
        return json.loads(raw.decode("utf-8"))


# ── Process launch ───────────────────────────────────────────────────────────


def _ping(port: str) -> bool:
    """True if a client is responsive on *port*."""
    try:
        _http_request(
            "POST",
            f"http://127.0.0.1:{port}/{_api_version()}/report",
            body=_minimal_report_data(),
            connect_timeout=POLL_CONNECT_TIMEOUT,
            read_timeout=POLL_READ_TIMEOUT,
        )
        return True
    except Exception:
        return False


def _find_running_client() -> str | None:
    for port in CLIENT_PORTS:
        if _ping(port):
            return port
    return None


def _client_process_alive() -> bool:
    """True if a client subprocess *we* spawned is still running.

    Guards against spawning a duplicate on a transient poll timeout: a live but
    momentarily busy client would otherwise get a second process that fails to
    bind the same port (EADDRINUSE) and dies, spinning a respawn loop that both
    pins the CPU and stalls startup. Mirrors the Blender addon's
    ``is_client_process_alive``.
    """
    proc = _process
    return proc is not None and proc.poll() is None


def _spawn(port: str) -> subprocess.Popen:
    binary = _ensure_client_binary_installed()

    creation_flags = 0
    if sys.platform == "win32":
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    log_file = open(_log_path(), "ab")  # noqa: SIM115
    args = launch_arguments(binary, port, _prefs_mod.prefs)
    log.info("Spawning Blendkit client: %s", " ".join(args))
    proc = subprocess.Popen(
        args,
        stdout=log_file,
        stderr=log_file,
        creationflags=creation_flags,
        close_fds=(sys.platform != "win32"),
    )
    log.info("Blendkit client PID %s on port %s", proc.pid, port)
    return proc


PROXY_CHOICES = ("SYSTEM", "ENVIRONMENT", "NONE", "CUSTOM")


def launch_arguments(binary: str, port: str, p: Any) -> list[str]:
    """Return the Client command line, with the same options the Blender add-on passes.

    Args:
        binary: Path of the Client executable.
        port: Port the Client listens on.
        p: Preferences object (``prefs.prefs``).

    Returns:
        The argument list for :class:`subprocess.Popen`.
    """
    proxy = str(getattr(p, "proxy_which", "") or "SYSTEM").upper()
    if proxy not in PROXY_CHOICES:
        proxy = "SYSTEM"
    global_dir = ""
    try:
        global_dir = p.global_dir_resolved()
    except Exception:
        global_dir = str(getattr(p, "global_dir", "") or "")
    args = [binary, "--port", port, "--server", global_vars.SERVER]
    if global_dir:
        args += ["--global_dir", global_dir]
    args += [
        "--proxy_which",
        proxy,
        "--proxy_address",
        str(getattr(p, "proxy_address", "") or "") if proxy == "CUSTOM" else "",
        "--trusted_ca_certs",
        str(getattr(p, "trusted_ca_certs", "") or ""),
        "--ssl_context",
        "ENABLED" if getattr(p, "ssl_verification", True) else "DISABLED",
        "--version",
        f"{ADDON_VERSION}.{ADDON_BUILD}",
        "--software",
        SOFTWARE_NAME,
        "--pid",
        str(_app_id),
    ]
    return args


def ensure_running(timeout: float = 8.0) -> str:
    """Make sure a client process is reachable; return its port.

    Thread-safe. Reuses any client already answering, never spawns a duplicate
    while our own process is still alive, and rotates to the next port when the
    client keeps dying on the current one (e.g. the port is taken by another
    program) instead of hammering the same dead port every call.
    """
    global _process, _active_port, _have_client, _unavailable_reason, _port_index

    with _state_lock:
        # 1. Reuse a client already answering on any known port (one from a
        #    previous Maya session, or our own once it has finished booting).
        existing = _find_running_client()
        if existing:
            _active_port = existing
            _have_client = True
            _unavailable_reason = None
            log.debug("Reusing client on port %s", existing)
            return existing

        # 2. A client WE spawned is still alive but just slow to answer the ping
        #    (booting). Do NOT spawn a duplicate: it would fail to bind the same
        #    port and die, spinning a respawn loop. Reuse its port — the poller
        #    keeps pinging and it will answer shortly.
        if _client_process_alive():
            _have_client = True
            _unavailable_reason = None
            log.debug("Client process still alive on port %s; not respawning", _active_port)
            return _active_port

        # 3. Spawn on the current port in the rotation.
        port = CLIENT_PORTS[_port_index % len(CLIENT_PORTS)]
        try:
            _process = _spawn(port)
        except FileNotFoundError as exc:
            # No binary on disk: latch the reason so the poller backs off and
            # the UI thread is not repeatedly stalled trying to start a client
            # that cannot exist until the user (re)builds it.
            _have_client = False
            _unavailable_reason = str(exc)
            raise
        _active_port = port

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _ping(port):
            log.info("Client ready on port %s", port)
            _have_client = True
            _unavailable_reason = None
            return port
        # The client exited before it answered — almost always the port is
        # occupied/blocked. Stop waiting on a dead port (that would burn the
        # whole timeout on every call) and rotate so the next attempt tries a
        # different port instead of retrying the same one.
        if _process is not None and _process.poll() is not None:
            with _state_lock:
                _port_index += 1
            next_port = CLIENT_PORTS[_port_index % len(CLIENT_PORTS)]
            log.warning(
                "Client exited on port %s (likely occupied); next attempt will use port %s",
                port,
                next_port,
            )
            break
        time.sleep(0.15)

    raise RuntimeError(f"Blendkit client did not respond on port {port} within {timeout}s (see log at {_log_path()})")


def client_unavailable_reason() -> str | None:
    """Return why the client is unavailable (e.g. missing binary), or ``None``."""
    return _unavailable_reason


def reset_availability() -> None:
    """Clear the unavailable latch so the next ``ensure_running`` retries fully.

    Called on an explicit user action (e.g. starting a search) so a freshly
    built/installed client is picked up without restarting Maya.
    """
    global _unavailable_reason
    _unavailable_reason = None


def should_poll_reports() -> bool:
    """True when the report poller should issue its blocking ``/report`` call.

    Skips polling while no client is running or the binary is known missing, so
    the 200 ms GUI-thread timer never blocks trying to reach a dead port.
    """
    return _have_client and _unavailable_reason is None


def shutdown() -> None:
    """Best-effort: ask the client to stop and reap the process.

    Only terminates the process if *we* spawned it; clients started by
    another Maya instance are left running for that instance to manage.
    """
    global _process
    try:
        _http_request("POST", f"{get_base_url()}/shutdown", body=_minimal_report_data())
    except Exception as exc:
        log.debug("Client shutdown request failed: %s", exc)
    with _state_lock:
        if _process is not None:
            try:
                _process.terminate()
            except Exception:
                pass
            _process = None


def unsubscribe() -> None:
    """Tell the Client this Maya session is going away (best effort).

    A Client shared with Blender or another Maya keeps running; it only drops
    this app's tasks and stops broadcasting to it.
    """
    if not _have_client:
        return
    try:
        _http_request(
            "POST",
            f"{get_base_url()}/addons/unsubscribe",
            body=_minimal_report_data(),
            connect_timeout=POLL_CONNECT_TIMEOUT,
            read_timeout=1.0,
        )
    except Exception as exc:
        log.debug("Client unsubscribe failed: %s", exc)


def _atexit_shutdown() -> None:
    unsubscribe()
    if _process is None:
        return
    try:
        shutdown()
    except Exception:
        pass


atexit.register(_atexit_shutdown)


# ── Request payload helpers ──────────────────────────────────────────────────


_software_version_cache: str | None = None


def software_version() -> str:
    """Maya's version string (e.g. ``2027``), or ``""`` outside Maya."""
    global _software_version_cache
    if _software_version_cache is None:
        try:
            import maya.cmds as cmds

            _software_version_cache = str(cmds.about(version=True) or "")
        except Exception:
            return ""
    return _software_version_cache


def _minimal_report_data(api_key: str = "") -> dict[str, Any]:
    """Smallest payload accepted by ``/report`` — also used as a ping."""
    return {
        "app_id": _app_id,
        "api_key": api_key,
        "addon_version": ADDON_VERSION,
        "platform_version": platform.platform(),
        "software": SOFTWARE_NAME,
        "software_version": software_version(),
        "project_name": "",
    }


def _prefs_block(api_key: str) -> dict[str, Any]:
    return {
        "api_key": api_key,
        "api_key_refresh": "",
        "api_key_timeout": 0,
        "scene_id": "",
        "app_id": _app_id,
        "unpack_files": False,
        "create_asset_library": False,
        "resolution": "ORIGINAL",
        "project_subdir": "",
        "global_dir": "",
        "binary_path": "",
        "addon_dir": "",
        "addon_module_name": "bk_maya",
    }


# ── Search ───────────────────────────────────────────────────────────────────

# ── OAuth ip──────────────────────────────────────────────────────────────────────────────────────


def send_oauth_verification_data(code_verifier: str, state: str) -> None:
    """Hand the PKCE verifier + state to the client so it can complete the
    redirect-callback exchange when the browser hits ``/consumer/exchange/``.
    """
    body = _minimal_report_data()
    body["code_verifier"] = code_verifier
    body["state"] = state
    _http_request("POST", f"{get_base_url()}/oauth2/verification_data", body=body)


def refresh_token(refresh_token_str: str, old_api_key: str = "") -> None:
    """Ask the client to refresh ``refresh_token_str``.  The new tokens come
    back as a ``login`` task on ``/report``.
    """
    body = _minimal_report_data(api_key=old_api_key)
    body["refresh_token"] = refresh_token_str
    _http_request("POST", f"{get_base_url()}/refresh_token", body=body)


def oauth2_logout(refresh_token_str: str, api_key: str = "") -> None:
    """Revoke tokens on the server via the client."""
    body = _minimal_report_data(api_key=api_key)
    body["refresh_token"] = refresh_token_str
    _http_request("POST", f"{get_base_url()}/oauth2/logout", body=body)


def get_user_profile(api_key: str = "") -> None:
    """Ask the client to fetch the logged-in user's profile.

    Mirrors the Blender addon: the client GETs ``/api/v1/me/`` and reports
    the result back on ``/report`` as a ``profiles/get_user_profile`` task.
    """
    body = _minimal_report_data(api_key=api_key)
    _http_request("POST", f"{get_base_url()}/profiles/get_user_profile", body=body)


# ── Ratings / bookmarks ──────────────────────────────────────────────────────


def send_rating(asset_id: str, rating_type: str, rating_value: float, api_key: str = "") -> None:
    """Send a rating for an asset via the client (fire-and-forget).

    *rating_type* is one of ``"quality"``, ``"working_hours"`` or
    ``"bookmarks"``.  For bookmarks, ``rating_value`` is ``1`` to bookmark and
    ``0`` to remove it.  The outcome is reported on ``/report`` as a
    ``ratings/send_rating`` task.
    """
    body = {
        "addon_version": ADDON_VERSION,
        "platform_version": platform.platform(),
        "app_id": _app_id,
        "api_key": api_key,
        "asset_id": asset_id,
        "rating_type": rating_type,
        "rating_value": rating_value,
    }
    _http_request("POST", f"{get_base_url()}/ratings/send_rating", body=body)


def get_bookmarks(api_key: str = "") -> None:
    """Ask the client to fetch the logged-in user's bookmarked assets.

    The result arrives on ``/report`` as a ``ratings/get_bookmarks`` task whose
    ``result`` is a search-results dict (a ``results`` list of assets).
    """
    body = _minimal_report_data(api_key=api_key)
    _http_request("POST", f"{get_base_url()}/ratings/get_bookmarks", body=body)


def post(path: str, body: dict[str, Any] | None = None, api_key: str = "") -> None:
    """Send a request whose result, if any, arrives later as a ``/report`` task.

    Args:
        path: Client endpoint, e.g. ``/ratings/get_rating``.
        body: Fields added to the standard report data.
        api_key: Access token of the logged-in user.
    """
    payload = _minimal_report_data(api_key=api_key)
    payload.update(body or {})
    _http_request("POST", f"{get_base_url()}{path}", body=payload)


def get_rating(asset_id: str, api_key: str = "") -> None:
    """Fetch the user's own ratings of an asset version (``ratings/get_rating`` task)."""
    post("/ratings/get_rating", {"asset_id": asset_id}, api_key)


def get_not_used_reasons(api_key: str = "") -> None:
    """Fetch the "I didn't use this" reasons (``ratings/get_not_used_reasons`` task)."""
    post("/ratings/get_not_used_reasons", {}, api_key)


def send_didnt_use(
    asset_id: str, reason_id: int | None = None, *, replace_rating: bool = False, api_key: str = ""
) -> None:
    """Report that the user did not use an asset version, optionally with a reason."""
    post(
        "/ratings/send_didnt_use",
        {"asset_id": asset_id, "didnt_use": True, "reason_id": reason_id, "replace_rating": replace_rating},
        api_key,
    )


def get_comments(asset_base_id: str, api_key: str = "") -> None:
    """Fetch an asset's comments (``comments/get_comments`` task), keyed by assetBaseId."""
    post("/comments/get_comments", {"asset_id": asset_base_id}, api_key)


def create_comment(asset_base_id: str, text: str, reply_to_id: int = 0, api_key: str = "") -> None:
    """Post a comment on an asset (``comments/create_comment`` task)."""
    post(
        "/comments/create_comment",
        {"asset_id": asset_base_id, "comment_text": text, "reply_to_id": int(reply_to_id), "is_validation": False},
        api_key,
    )


def report_usages(report: dict[str, Any], api_key: str = "") -> None:
    """Forward a scene usage report to the server, in the Blender add-on's format."""
    post("/report_usages", {"report": report}, api_key)


# ── Search ──────────────────────────────────────────────────────────────────────────────────────────────


def asset_search(
    *,
    urlquery: str,
    tempdir: str,
    asset_type: str,
    api_key: str = "",
    page_size: int = 24,
    next_url: str = "",
    get_next: bool = False,
    scene_uuid: str = "",
) -> str:
    """POST a search to the local client. Returns the task_id immediately.

    Actual results arrive via ``/report`` as a task of type ``search``.
    """
    body = {
        "PREFS": _prefs_block(api_key),
        "addon_version": ADDON_VERSION,
        "platform_version": platform.platform(),
        "api_key": api_key,
        "app_id": _app_id,
        "asset_type": asset_type,
        "blender_version": "0.0.0",  # client just echoes this back
        "get_next": get_next,
        "next": next_url,
        "page_size": page_size,
        "scene_uuid": scene_uuid or str(uuid.uuid4()),
        "tempdir": tempdir,
        "urlquery": urlquery,
        "is_validator": False,
        "history_id": "",
    }
    url = f"{get_base_url()}/blender/asset_search"
    resp = _http_request("POST", url, body=body)
    if not isinstance(resp, dict) or "task_id" not in resp:
        raise RuntimeError(f"Unexpected /asset_search response: {resp!r}")
    return resp["task_id"]


# ── Proxor (.prxc) on-demand download ────────────────────────────────────────


def asset_prxc_download(
    *,
    asset_base_id: str,
    download_url: str,
    file_path: str,
    api_key: str = "",
    scene_uuid: str = "",
) -> str:
    """Schedule a ``.prxc`` proxor download. Returns the task_id immediately.

    Completion arrives on ``/report`` as a ``prxc_download`` task whose
    ``data`` carries ``assetBaseId`` + ``file_path``.
    """
    body = {
        "PREFS": _prefs_block(api_key),
        "addon_version": ADDON_VERSION,
        "platform_version": platform.platform(),
        "api_key": api_key,
        "app_id": _app_id,
        "assetBaseId": asset_base_id,
        "download_url": download_url,
        "file_path": file_path,
        "scene_uuid": scene_uuid or str(uuid.uuid4()),
    }
    url = f"{get_base_url()}/blender/asset_prxc_download"
    resp = _http_request("POST", url, body=body)
    if not isinstance(resp, dict) or "task_id" not in resp:
        raise RuntimeError(f"Unexpected /asset_prxc_download response: {resp!r}")
    return resp["task_id"]


# ── Reports ──────────────────────────────────────────────────────────────────


def get_reports(api_key: str = "") -> list[dict[str, Any]]:
    """Poll ``/report`` and return the list of task dicts.

    The client deletes finished tasks after reporting them once, so any
    given completed task is delivered exactly one time.
    """
    global _failed_reports
    url = f"{get_base_url()}/report"
    try:
        resp = _http_request(
            "POST",
            url,
            body=_minimal_report_data(api_key),
            connect_timeout=POLL_CONNECT_TIMEOUT,
            read_timeout=POLL_READ_TIMEOUT,
        )
    except (urllib.error.URLError, Exception) as exc:
        _failed_reports += 1
        log.debug("Report poll failed (%d): %s", _failed_reports, exc)
        if _failed_reports >= _RESPAWN_AFTER_FAILURES:
            _failed_reports = 0
            _try_respawn()
        return []
    _failed_reports = 0
    if not isinstance(resp, list):
        return []
    return resp


def _try_respawn() -> None:
    """Restart the client after repeated /report failures.

    Mirrors Blender's ``handle_failed_reports`` recovery path.
    """
    global _process
    log.warning(
        "Client unresponsive after %d polls; attempting respawn.",
        _RESPAWN_AFTER_FAILURES,
    )
    with _state_lock:
        if _process is not None:
            try:
                _process.terminate()
            except Exception:
                pass
            _process = None
    try:
        ensure_running()
    except Exception as exc:
        log.error("Respawn failed: %s", exc)


# ── Settings sync (the Client is the source of truth) ─────────────────────────
#
# The Client owns a versioned settings store and broadcasts a Snapshot on every
# /report (task_type "settings") with a monotonically increasing ``revision``.
# These thin helpers let a plugin read the store directly and push changes up;
# the reconcile logic (revision debounce, adopt/offer) lives in
# ``core.client_settings``.


def get_settings() -> dict[str, Any] | None:
    """GET the current settings Snapshot from the Client (``None`` on failure)."""
    try:
        return _http_request("GET", f"{get_base_url()}/settings/get")
    except Exception as exc:
        log.debug("get_settings failed: %s", exc)
        return None


def set_shared_settings(**fields: Any) -> dict[str, Any] | None:
    """Patch shared settings (e.g. ``server=...``); returns the new Snapshot."""
    return _http_request("POST", f"{get_base_url()}/settings/set", body=fields)


def set_variable(variable: str, value: str, plugin: str = "") -> dict[str, Any] | None:
    """Store a free-form variable, namespaced under *plugin* when non-empty."""
    return _http_request(
        "POST",
        f"{get_base_url()}/settings/set_variable",
        body={"plugin": plugin, "variable": variable, "value": value},
    )


def set_executable(name: str, path: str, version: str = "", args: list[str] | None = None) -> dict[str, Any] | None:
    """Register/replace a named executable (e.g. ``blender``) the Client shares.

    Returns the new settings Snapshot so the caller can apply it immediately.
    """
    body: dict[str, Any] = {"name": name, "path": path}
    if version:
        body["version"] = version
    if args:
        body["args"] = args
    return _http_request("POST", f"{get_base_url()}/executable/set", body=body)


def get_executables(name: str, version: str = "") -> list[dict[str, Any]]:
    """Return the Client's stored executables for *name* (highest version first)."""
    query = {"name": name}
    if version:
        query["version"] = version
    url = f"{get_base_url()}/executable/get?{urllib.parse.urlencode(query)}"
    try:
        resp = _http_request("GET", url)
    except Exception as exc:
        log.debug("get_executables failed: %s", exc)
        return []
    if isinstance(resp, dict) and isinstance(resp.get("executables"), list):
        return resp["executables"]
    return []


# ── Task callback registry ───────────────────────────────────────────────────
#
# A search request returns a task_id immediately; the caller registers a
# pair of callbacks for that id, and the UI's report poller dispatches the
# matching ``search`` task back to them when the client completes it.
#
# Thumbnail tasks are not keyed by task_id (they're per-asset) and are
# instead dispatched by ``assetBaseId`` via ``ThumbRegistry``.

SearchCallback = Callable[[dict[str, Any]], None]  # (result dict)
ErrorCallback = Callable[[str], None]


class _SearchRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cbs: dict[str, tuple[SearchCallback, ErrorCallback | None]] = {}

    def register(
        self,
        task_id: str,
        on_result: SearchCallback,
        on_error: ErrorCallback | None = None,
    ) -> None:
        with self._lock:
            self._cbs[task_id] = (on_result, on_error)

    def pop(self, task_id: str) -> tuple[SearchCallback, ErrorCallback | None] | None:
        with self._lock:
            return self._cbs.pop(task_id, None)

    def clear(self) -> None:
        with self._lock:
            self._cbs.clear()


search_registry = _SearchRegistry()


class _ThumbRegistry:
    """Map ``assetBaseId`` → callback for thumbnail download notifications.

    Also remembers the most recently delivered path per asset so a tile
    that registers *after* the client already reported the download (the
    client deletes finished tasks after one ``/report`` poll) can pick
    up the file immediately.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cbs: dict[str, Callable[[str], None]] = {}
        self._cached: dict[str, str] = {}

    def register(self, asset_base_id: str, cb: Callable[[str], None]) -> None:
        """Register *cb*. If a path was already delivered for this id, fire
        *cb* immediately and drop the registration.
        """
        if not asset_base_id:
            return
        with self._lock:
            path = self._cached.get(asset_base_id)
            if path and os.path.exists(path):
                # Fire outside the lock
                pass
            else:
                if path:
                    # Stale entry — file vanished; drop so future deliver
                    # for this id can still wake us up.
                    self._cached.pop(asset_base_id, None)
                self._cbs[asset_base_id] = cb
                return
        try:
            cb(path)
        except Exception:
            log.exception("Thumb callback raised on replay for %s", asset_base_id)

    def unregister(self, asset_base_id: str) -> None:
        with self._lock:
            self._cbs.pop(asset_base_id, None)

    def deliver(self, asset_base_id: str, path: str) -> Callable[[str], None] | None:
        """Record *path* for *asset_base_id* and return the callback (if any)
        that the dispatcher should invoke.
        """
        with self._lock:
            self._cached[asset_base_id] = path
            return self._cbs.pop(asset_base_id, None)

    def clear(self) -> None:
        with self._lock:
            self._cbs.clear()
            self._cached.clear()


thumb_registry = _ThumbRegistry()


class _PrxcRegistry:
    """Map ``assetBaseId`` → callback for .prxc download notifications.

    Mirrors :class:`_ThumbRegistry`: if the client already finished the
    download before the caller registered (the client deletes finished
    tasks after one ``/report`` poll), the cached path is delivered
    immediately on ``register()``.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cbs: dict[str, Callable[[str], None]] = {}
        self._cached: dict[str, str] = {}

    def register(self, asset_base_id: str, cb: Callable[[str], None]) -> None:
        if not asset_base_id:
            return
        with self._lock:
            path = self._cached.get(asset_base_id)
            if not (path and os.path.exists(path)):
                self._cbs[asset_base_id] = cb
                return
        try:
            cb(path)
        except Exception:
            log.exception("Proxor callback raised on replay for %s", asset_base_id)

    def unregister(self, asset_base_id: str) -> None:
        with self._lock:
            self._cbs.pop(asset_base_id, None)

    def deliver(self, asset_base_id: str, path: str) -> Callable[[str], None] | None:
        with self._lock:
            self._cached[asset_base_id] = path
            return self._cbs.pop(asset_base_id, None)

    def clear(self) -> None:
        with self._lock:
            self._cbs.clear()
            self._cached.clear()


prxc_registry = _PrxcRegistry()


LoginCallback = Callable[[dict[str, Any], str, str], None]
"""(result_dict, status, message) — status is 'finished' or 'error'."""

_login_lock = threading.Lock()
_login_cb: LoginCallback | None = None


def set_login_callback(cb: LoginCallback | None) -> None:
    """Register the callback invoked when a ``login`` task is reported.

    Only one callback is active at a time — used by ``core.auth``.
    """
    global _login_cb
    with _login_lock:
        _login_cb = cb


ProfileCallback = Callable[[dict[str, Any], str, str], None]
"""(result_dict, status, message) — status is 'finished' or 'error'."""

_profile_lock = threading.Lock()
_profile_cb: ProfileCallback | None = None


def set_profile_callback(cb: ProfileCallback | None) -> None:
    """Register the callback invoked when a ``profiles/get_user_profile`` task
    is reported. Only one callback is active at a time — used by ``core.auth``.
    """
    global _profile_cb
    with _profile_lock:
        _profile_cb = cb


TaskListener = Callable[[dict[str, Any]], None]
_task_listeners: dict[str, list[TaskListener]] = {}


def add_task_listener(task_type: str, cb: TaskListener) -> None:
    """Call *cb(task)* for every reported task of *task_type* (GUI thread)."""
    listeners = _task_listeners.setdefault(task_type, [])
    if cb not in listeners:
        listeners.append(cb)


def remove_task_listener(task_type: str, cb: TaskListener) -> None:
    listeners = _task_listeners.get(task_type) or []
    if cb in listeners:
        listeners.remove(cb)


def _notify_task_listeners(task: dict[str, Any]) -> None:
    for cb in list(_task_listeners.get(task.get("task_type", ""), ())):
        try:
            cb(task)
        except Exception:
            log.exception("Task listener for %s raised", task.get("task_type"))


def dispatch_tasks(tasks: list[dict[str, Any]]) -> None:
    """Route completed tasks to the appropriate registered callback.

    Safe to call from the GUI thread (which is where the poller runs).
    """
    for task in tasks:
        ttype = task.get("task_type", "")
        status = task.get("status", "")
        _notify_task_listeners(task)

        if ttype == "search":
            if status not in ("finished", "error"):
                continue
            entry = search_registry.pop(task.get("task_id", ""))
            if entry is None:
                continue
            on_result, on_error = entry
            if status == "finished":
                result = task.get("result") or {}
                try:
                    on_result(result)
                except Exception:
                    log.exception("Search result callback raised")
            else:
                msg = task.get("message") or "Search failed"
                if on_error:
                    try:
                        on_error(msg)
                    except Exception:
                        log.exception("Search error callback raised")

        elif ttype == "thumbnail_download":
            if status != "finished":
                continue
            data = task.get("data") or {}
            base_id = data.get("assetBaseId") or ""
            path = data.get("image_path") or ""
            if not (base_id and path):
                continue
            cb = thumb_registry.deliver(base_id, path)
            if cb is None:
                continue
            try:
                cb(path)
            except Exception:
                log.exception("Thumbnail callback raised for %s", base_id)

        elif ttype == "prxc_download":
            if status != "finished":
                continue
            data = task.get("data") or {}
            base_id = data.get("assetBaseId") or ""
            path = data.get("file_path") or ""
            if not (base_id and path):
                continue
            cb = prxc_registry.deliver(base_id, path)
            if cb is None:
                continue
            try:
                cb(path)
            except Exception:
                log.exception("Proxor callback raised for %s", base_id)

        elif ttype == "login":
            with _login_lock:
                cb = _login_cb
            if cb is None:
                continue
            result = task.get("result") or {}
            message = task.get("message") or ""
            try:
                cb(result, status, message)
            except Exception:
                log.exception("Login callback raised")

        elif ttype == "profiles/get_user_profile":
            if status not in ("finished", "error"):
                continue
            with _profile_lock:
                pcb = _profile_cb
            if pcb is None:
                continue
            result = task.get("result") or {}
            message = task.get("message") or ""
            try:
                pcb(result, status, message)
            except Exception:
                log.exception("Profile callback raised")

        elif ttype == "settings":
            # The Client broadcasts its settings Snapshot on every /report.
            # Reconcile (revision-debounced adopt) in core.client_settings.
            if status != "finished":
                continue
            snap = task.get("result") or {}
            if isinstance(snap, dict) and snap:
                from . import client_settings

                try:
                    client_settings.on_snapshot(snap)
                except Exception:
                    log.exception("Settings snapshot apply raised")

        elif ttype == "ratings/get_bookmarks":
            if status != "finished":
                if status == "error":
                    log.debug("get_bookmarks failed: %s", task.get("message") or "")
                continue
            result = task.get("result") or {}
            assets = result.get("results") or []
            ids = {a.get("id") for a in assets if isinstance(a, dict) and a.get("id")}
            from . import bookmarks

            try:
                bookmarks.on_bookmarks_loaded(ids)
            except Exception:
                log.exception("Bookmarks load handler raised")

        elif ttype == "ratings/send_rating":
            if status == "error":
                log.warning("send_rating failed: %s", task.get("message") or "")
