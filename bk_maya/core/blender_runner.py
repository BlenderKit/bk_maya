"""Run Blender as a background subprocess and stream progress to Qt callers.

The class :class:`BlenderJob` wraps a ``QProcess`` that executes
``blender --background --python <script> -- <json-args>``.  The background
script (see :mod:`bk_maya.scripts.bg_download`) must print progress lines
in the form::

    BK_PROGRESS <0..1> <message>
    BK_STATUS   <status-string>
    BK_DONE     <output-path>
    BK_ERROR    <message>

Anything else is treated as plain Blender log output.

Auto-detection of ``blender.exe`` (Blender 5.0+ required):

1. ``prefs.blender_exe`` if set and existing.
2. ``BLENDER_PATH`` env var.
3. ``shutil.which("blender")``.
4. Common install dirs on Windows / macOS / Linux (latest version first).

Use :func:`find_blender_executable` for a one-off lookup, or instantiate
:class:`BlenderJob` to run a script asynchronously.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from qtpy.QtCore import QObject, QProcess, QProcessEnvironment, Signal

from .prefs import prefs

log = logging.getLogger(__name__)

MIN_BLENDER_MAJOR = 5
"""Minimum supported Blender major version."""

_VERSION_RE = re.compile(r"Blender\s+(\d+)\.(\d+)(?:\.(\d+))?", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Auto-detection
# ---------------------------------------------------------------------------


def _candidate_paths() -> list[str]:
    """Return platform-specific candidate paths, newest-version first."""
    out: list[str] = []
    if sys.platform == "win32":
        for root in (
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        ):
            base = Path(root) / "Blender Foundation"
            if base.is_dir():
                versions = sorted(
                    (p for p in base.iterdir() if p.is_dir() and p.name.lower().startswith("blender")),
                    key=lambda p: p.name,
                    reverse=True,
                )
                out.extend(str(v / "blender.exe") for v in versions)
    elif sys.platform == "darwin":
        out.extend(
            [
                "/Applications/Blender.app/Contents/MacOS/Blender",
                os.path.expanduser("~/Applications/Blender.app/Contents/MacOS/Blender"),
            ]
        )
    else:  # Linux / other
        out.extend(
            d if d.endswith("blender") else os.path.join(d, "blender")
            for d in (
                "/usr/bin",
                "/usr/local/bin",
                "/opt/blender/blender",
                os.path.expanduser("~/blender/blender"),
            )
        )
    return out


def resolve_macos_app(path: str) -> str:
    """Resolve a macOS ``Blender.app`` bundle to its inner executable.

    On macOS Blender ships as an application bundle. File pickers return the
    ``.app`` directory rather than the runnable binary inside it, so map any
    ``*.app`` path to ``<app>/Contents/MacOS/Blender``. Non-macOS paths and
    paths that are already the inner binary are returned unchanged.
    """
    if sys.platform != "darwin" or not path:
        return path
    # Normalise a trailing slash (e.g. "/Applications/Blender.app/").
    stripped = path.rstrip("/")
    if stripped.endswith(".app"):
        inner = os.path.join(stripped, "Contents", "MacOS", "Blender")
        if os.path.isfile(inner):
            return inner
    return path


def find_blender_executable() -> str:
    """Locate a usable Blender executable.  Returns "" if none found."""
    # 1) User pref
    candidate = (prefs.blender_exe or "").strip()
    if candidate:
        candidate = resolve_macos_app(candidate)
        if os.path.isfile(candidate):
            return candidate

    # 2) Env var
    env = os.environ.get("BLENDER_PATH", "").strip()
    if env and os.path.isfile(env):
        return env

    # 3) PATH
    which = shutil.which("blender") or (shutil.which("blender.exe") if sys.platform == "win32" else None)
    if which:
        return which

    # 4) Common install dirs
    for p in _candidate_paths():
        if os.path.isfile(p):
            return p
    return ""


# Environment variables that a host DCC (e.g. Maya) injects to point Python at
# its *own* bundled interpreter. Blender ships and uses its own Python, and it
# aborts on startup ("Failed to import encodings module" / access violations) if
# it inherits these — so we strip them from every Blender subprocess we spawn.
_PYTHON_ENV_VARS_TO_STRIP = (
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "PYTHONEXECUTABLE",
    "PYTHONNOUSERSITE",
    "PYTHONUSERBASE",
    "PYTHONDONTWRITEBYTECODE",
)


def blender_subprocess_env() -> dict[str, str]:
    """Return a copy of the current environment safe for launching Blender.

    Maya (and other DCC hosts) set ``PYTHONHOME``/``PYTHONPATH`` to their own
    interpreter. Blender uses its bundled Python and crashes if it inherits
    those, so we remove them here.
    """
    env = dict(os.environ)
    for var in _PYTHON_ENV_VARS_TO_STRIP:
        env.pop(var, None)
    return env


def query_blender_version(exe_path: str, *, timeout: float = 5.0) -> tuple[int, int, int] | None:
    """Run ``<blender> --version`` and parse the version triple.

    The result is cached in :data:`prefs.blender_version_cache`, keyed by the
    executable path plus its modification time and size.  Once a path has been
    validated (e.g. in Settings) the version is reused without spawning a new
    subprocess, so repeated drags don't re-run ``blender --version`` every time.
    Only successful detections are cached, so a failing path is still retried.

    Returns ``None`` on failure.
    """
    if not exe_path or not os.path.isfile(exe_path):
        return None

    sig = _version_cache_sig(exe_path)
    if sig:
        cached = prefs.blender_version_cache.get(sig)
        parsed = _parse_version_str(cached)
        if parsed is not None:
            return parsed

    try:
        proc = subprocess.run(
            [exe_path, "--version"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=blender_subprocess_env(),
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        first_line = (proc.stdout or "").splitlines()[0] if proc.stdout else ""
        m = _VERSION_RE.search(first_line)
        if not m:
            return None
        version = (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None

    if sig:
        _store_version_cache(sig, version)
    return version


def _version_cache_sig(exe_path: str) -> str:
    """Return a cache key of ``"<path>|<mtime>|<size>"``, or "" if unavailable."""
    try:
        st = os.stat(exe_path)
    except OSError:
        return ""
    return f"{exe_path}|{int(st.st_mtime)}|{st.st_size}"


def _parse_version_str(value: str | None) -> tuple[int, int, int] | None:
    """Parse a cached ``"X.Y.Z"`` string back into a version triple."""
    if not value:
        return None
    parts = value.split(".")
    if len(parts) != 3:
        return None
    try:
        return (int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        return None


def _store_version_cache(sig: str, version: tuple[int, int, int]) -> None:
    """Persist a detected version, keeping only the most recent few entries."""
    value = ".".join(str(x) for x in version)
    if prefs.blender_version_cache.get(sig) == value:
        return
    prefs.blender_version_cache[sig] = value
    # Bound the cache so stale entries (old paths/builds) don't accumulate.
    if len(prefs.blender_version_cache) > 8:
        for key in list(prefs.blender_version_cache)[:-8]:
            prefs.blender_version_cache.pop(key, None)
    try:
        prefs.save()
    except Exception:
        log.debug("Could not persist Blender version cache", exc_info=True)


def version_meets_min(version: tuple[int, int, int] | None) -> bool:
    return bool(version) and version[0] >= MIN_BLENDER_MAJOR


# ---------------------------------------------------------------------------
# Background job
# ---------------------------------------------------------------------------


class BlenderJob(QObject):
    """Spawn Blender headless and stream parsed progress signals.

    Signals
    -------
    progress(float, str)
        ``0.0..1.0`` fraction + status message.
    status(str)
        High-level status string (``"downloading"``, ``"importing"``, …).
    finished(str)
        Output file path on success.
    failed(str)
        Error message on failure (process error or BK_ERROR line).
    log_line(str)
        Raw stdout/stderr line (useful for the developer console).
    """

    progress = Signal(float, str)
    status = Signal(str)
    finished = Signal(str)
    failed = Signal(str)
    log_line = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._proc: QProcess | None = None
        self._buffer = ""
        self._last_output_path = ""
        self._error_emitted = False

    # ------------------------------------------------------------------
    def start(
        self,
        script_path: str,
        script_args: list[str],
        *,
        blender_exe: str = "",
        extra_env: dict[str, str] | None = None,
    ) -> bool:
        """Launch Blender.  Returns True on successful start.

        *extra_env* is added to the environment of the Blender process.

        On failure the :pyattr:`failed` signal is emitted synchronously.
        """
        exe = blender_exe or find_blender_executable()
        if not exe:
            self.failed.emit(
                "Blender executable not found. Set the path in Blendkit → Settings → Files → Blender Executable."
            )
            return False
        if not os.path.isfile(script_path):
            self.failed.emit(f"Background script missing: {script_path}")
            return False

        argv = ["--background", "--factory-startup", "--python", script_path, "--", *script_args]

        self._proc = QProcess(self)
        self._proc.setProcessChannelMode(QProcess.MergedChannels)
        self._proc.readyReadStandardOutput.connect(self._read_stdout)
        self._proc.errorOccurred.connect(self._on_error)
        self._proc.finished.connect(self._on_finished)

        # Launch Blender with a sanitized environment so its bundled Python is
        # used instead of the host DCC's (Maya sets PYTHONHOME/PYTHONPATH).
        proc_env = QProcessEnvironment()
        for key, value in {**blender_subprocess_env(), **(extra_env or {})}.items():
            proc_env.insert(key, value)
        self._proc.setProcessEnvironment(proc_env)

        log.info("Launching Blender: %s %s", exe, " ".join(argv))
        self._proc.start(exe, argv)
        if not self._proc.waitForStarted(5000):
            self.failed.emit(f"Failed to start Blender ({exe}).")
            return False
        return True

    # ------------------------------------------------------------------
    def cancel(self) -> None:
        if self._proc and self._proc.state() != QProcess.NotRunning:
            self._proc.kill()

    # ------------------------------------------------------------------
    # Stdout parsing
    # ------------------------------------------------------------------
    def _read_stdout(self) -> None:
        if not self._proc:
            return
        chunk = bytes(self._proc.readAllStandardOutput()).decode(errors="replace")
        self._buffer += chunk
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._handle_line(line.rstrip("\r"))

    def _handle_line(self, line: str) -> None:
        if not line:
            return
        self.log_line.emit(line)
        # Blender's crash-handler prints these once per worker thread; capture
        # the first one as a user-facing failure and stop the process so we
        # don't flood the log with hundreds of identical lines.
        if not self._error_emitted and "EXCEPTION_ACCESS_VIOLATION" in line:
            self._error_emitted = True
            self.failed.emit(
                "Blender crashed (EXCEPTION_ACCESS_VIOLATION). The installed "
                "Blender version may be incompatible \u2014 Blender 5.0 or newer "
                "is required. Check Settings \u2192 Files."
            )
            if self._proc and self._proc.state() != QProcess.NotRunning:
                self._proc.kill()
            return
        if line.startswith("BK_PROGRESS "):
            parts = line.split(" ", 2)
            try:
                frac = max(0.0, min(1.0, float(parts[1])))
            except (IndexError, ValueError):
                return
            msg = parts[2] if len(parts) > 2 else ""
            self.progress.emit(frac, msg)
        elif line.startswith("BK_STATUS "):
            self.status.emit(line[len("BK_STATUS ") :].strip())
        elif line.startswith("BK_DONE "):
            self._last_output_path = line[len("BK_DONE ") :].strip()
        elif line.startswith("BK_ERROR "):
            self._error_emitted = True
            self.failed.emit(line[len("BK_ERROR ") :].strip())

    # ------------------------------------------------------------------
    def _on_error(self, err) -> None:  # QProcess.ProcessError
        if not self._error_emitted:
            self._error_emitted = True
            self.failed.emit(f"Blender process error: {err}")

    def _on_finished(self, exit_code: int, _exit_status) -> None:
        # Drain any remaining buffered partial line
        if self._buffer:
            self._handle_line(self._buffer)
            self._buffer = ""

        if self._error_emitted:
            return
        if exit_code != 0:
            self.failed.emit(f"Blender exited with code {exit_code}.")
            return
        if not self._last_output_path:
            self.failed.emit("Blender finished but produced no output file.")
            return
        self.finished.emit(self._last_output_path)
