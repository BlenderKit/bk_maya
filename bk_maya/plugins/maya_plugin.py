"""Blendkit Maya plugin entry point.

Only this file appears in Maya's Plug-in Manager.
Loading it:
  1. Adds the repo root and bk_maya/lib to sys.path so all bk_maya.* imports work.
  2. Installs a logging handler that routes Python log records to Maya's output window.
  3. Adds a "Blendkit" top-level menu to the main Maya window.
"""

from __future__ import annotations

import logging
import os
import sys

import maya.api.OpenMaya as om2

# Make the addon root (parent of bk_maya/) importable *now* — Maya imports this
# plug-in module before initializePlugin() runs its own sys.path setup, and we
# want the centralised version available at import time for the menu/About text.
# Maya may execute this module without defining __file__, so resolve it via the
# call stack as a fallback.
try:
    _THIS_FILE = __file__
except NameError:
    import inspect

    _THIS_FILE = inspect.getfile(inspect.currentframe())
_THIS_DIR = os.path.dirname(os.path.abspath(_THIS_FILE))  # .../bk_maya/plugins
_BK_DIR = os.path.dirname(_THIS_DIR)  # .../bk_maya
_ADDON_ROOT = os.path.dirname(_BK_DIR)  # addon root
if _ADDON_ROOT not in sys.path:
    sys.path.insert(0, _ADDON_ROOT)

try:
    from bk_maya._version import get_version as _get_version

    PLUGIN_VERSION = _get_version()
except Exception:  # pragma: no cover - defensive: never block plug-in load
    PLUGIN_VERSION = "1.0.dev"

VENDOR = "Blender Kit s.r.o."
_MENU_NAME = "BlendkitMenu"


# ---------------------------------------------------------------------------
# Logging — route Python log records to Maya's Script Editor output
# ---------------------------------------------------------------------------


class _MayaLogHandler(logging.Handler):
    """Forwards Python logging to om2.MGlobal so output appears in Script Editor."""

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        try:
            if record.levelno >= logging.ERROR:
                om2.MGlobal.displayError(msg)
            elif record.levelno >= logging.WARNING:
                om2.MGlobal.displayWarning(msg)
            else:
                om2.MGlobal.displayInfo(msg)
        except Exception:
            pass  # never crash Maya's main thread from a log handler


def _install_maya_log_handler() -> None:
    """Add a Maya Script-Editor handler to the bk_maya root logger.

    Must be called *after* _ensure_paths() so bk_maya.core.log is importable.
    configure_loggers() is called first (stdout handler + Blendkit formatter),
    then this handler is appended so logs go to *both* stdout and Script Editor.
    """
    from bk_maya.core.log import BlendkitFormatter

    root = logging.getLogger("bk_maya")
    if not any(isinstance(h, _MayaLogHandler) for h in root.handlers):
        handler = _MayaLogHandler()
        handler.setFormatter(
            BlendkitFormatter(
                fmt="%(levelname)s%(name)s: %(message)s",
                datefmt="%H:%M:%S",
            )
        )
        root.addHandler(handler)
        print("[Blendkit] Maya log handler installed.")


# ---------------------------------------------------------------------------
# Path bootstrap
# ---------------------------------------------------------------------------


def _ensure_paths(plugin_dir: str) -> None:
    """Add repo root and bk_maya/lib to sys.path.

    *plugin_dir* is returned by MFnPlugin.loadPath() — the directory that
    contains this file, i.e. <repo>/bk_maya/plugins/.
    """
    bk_maya_dir = os.path.dirname(plugin_dir)
    repo_dir = os.path.dirname(bk_maya_dir)
    lib_dir = os.path.join(bk_maya_dir, "lib")
    for extra in (repo_dir, lib_dir):
        if os.path.isdir(extra) and extra not in sys.path:
            sys.path.insert(0, extra)
            print(f"[Blendkit] sys.path += {extra}")


# ---------------------------------------------------------------------------
# Top-level menu
# ---------------------------------------------------------------------------


def _build_menu() -> None:
    """Create the Blendkit menu, including links to the GitHub issue forms."""
    import maya.cmds as cmds  # type: ignore
    import maya.mel as mel  # type: ignore

    # Remove stale menu (safe to re-run on reload)
    if cmds.menu(_MENU_NAME, exists=True):
        cmds.deleteUI(_MENU_NAME, menu=True)
        print("[Blendkit] Removed stale menu.")

    main_window = mel.eval("$_bk_tmp = $gMainWindow")
    cmds.menu(_MENU_NAME, label="Blendkit", parent=main_window, tearOff=True)

    # ── Asset bar ────────────────────────────────────────────────────────────
    cmds.menuItem(
        label="Open Asset Bar",
        annotation="Dock the Blendkit asset browser panel",
        command=("import bk_maya.ui.asset_bar as _ab; _ab.open_asset_bar()"),
    )

    cmds.menuItem(divider=True)

    # ── Account ──────────────────────────────────────────────────────────────
    cmds.menuItem(
        label="Log In…",
        annotation="Authenticate with your Blendkit account",
        command=(
            "import threading, bk_maya.core.auth as _a;"
            "threading.Thread(target=_a.login, daemon=True).start();"
            "print('[Blendkit] Browser login started.')"
        ),
    )
    cmds.menuItem(
        label="Sign Up…",
        annotation="Create a Blendkit account in the browser, then log in",
        command=(
            "import threading, bk_maya.core.auth as _a;"
            "threading.Thread(target=lambda: _a.login(signup=True), daemon=True).start();"
            "print('[Blendkit] Browser sign-up started.')"
        ),
    )
    cmds.menuItem(
        label="Log Out",
        annotation="Revoke stored credentials",
        command=("import bk_maya.core.auth as _a; _a.logout();print('[Blendkit] Logged out.')"),
    )

    cmds.menuItem(divider=True)

    # ── Assets in the scene ──────────────────────────────────────────────────
    cmds.menuItem(
        label="Change Resolution of Selected Asset…",
        annotation="Download another texture resolution of the selected Blendkit asset and swap it in",
        command="import bk_maya.ui.scene_actions as _sa; _sa.change_selected_resolution()",
    )

    cmds.menuItem(divider=True)

    # ── Settings ─────────────────────────────────────────────────────────────
    cmds.menuItem(
        label="Settings…",
        annotation="Open Blendkit preferences window",
        command=("import bk_maya.ui.settings_dialog as _sd; _sd.open_settings()"),
    )

    cmds.menuItem(
        label="Check for Updates…",
        annotation="Check GitHub for a newer Blendkit release",
        command=("import bk_maya.plugins.maya_plugin as _mp; _mp.check_for_updates_interactive()"),
    )

    cmds.menuItem(divider=True)

    cmds.menuItem(
        label="Report a Bug…",
        annotation="Open a GitHub bug report with environment information",
        command="import bk_maya.core.issue_reporting as _ir; _ir.open_bug_report()",
    )
    cmds.menuItem(
        label="Request a Feature…",
        annotation="Open the GitHub feature request form",
        command="import bk_maya.core.issue_reporting as _ir; _ir.open_feature_request()",
    )

    cmds.menuItem(divider=True)

    # ── About ─────────────────────────────────────────────────────────────────
    cmds.menuItem(
        label=f"About  (v{PLUGIN_VERSION})",
        command=f"print('[Blendkit] Blendkit Maya plugin v{PLUGIN_VERSION} — Blender Kit s.r.o.')",
    )

    print(f"[Blendkit] Menu '{_MENU_NAME}' added to main window.")


def _remove_menu() -> None:
    import maya.cmds as cmds  # type: ignore

    if cmds.menu(_MENU_NAME, exists=True):
        cmds.deleteUI(_MENU_NAME, menu=True)
        print("[Blendkit] Menu removed.")


# ---------------------------------------------------------------------------
# Update check
# ---------------------------------------------------------------------------


def _maybe_check_for_updates() -> None:
    """Kick off a background check for a newer plugin release, if enabled.

    Respects ``prefs.check_for_updates`` (default on) and
    ``prefs.include_alpha_updates`` (default off). Runs on a worker thread so
    Maya's UI is never blocked; the result is only logged.
    """
    try:
        from bk_maya.core import updates
        from bk_maya.core.prefs import prefs
    except Exception as exc:  # pragma: no cover - never block plug-in load
        print(f"[Blendkit] Update check unavailable: {exc}")
        return

    if not prefs.check_for_updates:
        return

    def _on_result(result: updates.UpdateResult) -> None:
        if result.update_available and result.latest is not None:
            channel = "alpha" if result.latest.prerelease else "stable"
            log = logging.getLogger("bk_maya.plugins.maya_plugin")
            log.info(
                "A newer Blendkit release is available: %s (%s). You are running %s. Download it at %s",
                result.latest.version,
                channel,
                result.current_version,
                updates.RELEASES_PAGE,
            )

    try:
        updates.check_for_update_async(_on_result)
    except Exception as exc:
        print(f"[Blendkit] Update check could not start: {exc}")


def check_for_updates_interactive() -> None:
    """Menu-triggered update check that always reports the outcome in a dialog.

    Unlike the silent startup check this ignores ``prefs.check_for_updates`` (the
    user explicitly asked) but still honours ``prefs.include_alpha_updates`` for
    whether alpha builds are considered. The GitHub request runs on a worker
    thread; the dialog is shown back on Maya's main thread via ``evalDeferred``.
    """
    try:
        import maya.cmds as cmds

        from bk_maya.core import updates
    except Exception as exc:
        print(f"[Blendkit] Update check unavailable: {exc}")
        return

    def _show(title: str, message: str) -> None:
        # Marshal the dialog back onto Maya's main thread.
        def _dialog() -> None:
            try:
                cmds.confirmDialog(title=title, message=message, button=["OK"])
            except Exception as exc:
                print(f"[Blendkit] {title}: {message} ({exc})")

        try:
            cmds.evalDeferred(_dialog)
        except Exception:
            _dialog()

    def _on_result(result: updates.UpdateResult) -> None:
        if result.update_available and result.latest is not None:
            channel = "alpha" if result.latest.prerelease else "stable"
            _show(
                "Blendkit — Update Available",
                f"A newer {channel} release is available:\n\n"
                f"    {result.latest.version}\n\n"
                f"You are running {result.current_version}.\n\n"
                f"Download it from:\n{updates.RELEASES_PAGE}",
            )
        elif result.latest is not None:
            _show(
                "Blendkit — Up To Date",
                f"You are running the latest release ({result.current_version}).",
            )
        else:
            _show(
                "Blendkit — Update Check Failed",
                "Could not reach GitHub to check for updates. Please check your internet connection and try again.",
            )

    updates.check_for_update_async(_on_result)


# ---------------------------------------------------------------------------
# Maya plugin API
# ---------------------------------------------------------------------------


def maya_useNewAPI() -> None:
    """Declare Maya Python API 2.0 usage."""


def initializePlugin(plugin: om2.MObject) -> None:
    fn = om2.MFnPlugin(plugin, VENDOR, PLUGIN_VERSION)
    _ensure_paths(fn.loadPath())

    # Configure all bk_maya.* loggers (stdout + API-key masking + emoji prefix)
    from bk_maya.core.log import configure_loggers

    configure_loggers()

    # Also pipe to Maya's Script Editor
    _install_maya_log_handler()

    # Auto-load the placement-locator plug-in (drag-to-place visual).
    # It's a separate Maya plug-in file living next to this one, mirroring
    # the proxor pattern (one .py plug-in per locator/draw-override).
    try:
        import maya.cmds as cmds

        plugin_name = "placement_locator"
        plugin_path = os.path.join(fn.loadPath(), plugin_name + ".py")
        if not cmds.pluginInfo(plugin_name, query=True, loaded=True):
            cmds.loadPlugin(plugin_path, quiet=True)
        # Persist across Maya restarts.
        cmds.pluginInfo(plugin_name, edit=True, autoload=True)
        print(f"[Blendkit] {plugin_name} plug-in auto-loaded.")
    except Exception as exc:
        print(f"[Blendkit] Placement locator not auto-loaded: {exc}")

    try:
        _build_menu()
    except Exception as exc:
        print(f"[Blendkit] Menu not created: {exc}")

    # Report Blendkit assets present in saved scenes (creator credit).
    try:
        from bk_maya.core import scene_assets

        scene_assets.register_callbacks()
    except Exception as exc:
        print(f"[Blendkit] Scene-save callback not registered: {exc}")

    # Non-blocking check for a newer release (respects user prefs).
    _maybe_check_for_updates()

    print(f"[Blendkit] Plugin initialized (v{PLUGIN_VERSION})")


def uninitializePlugin(plugin: om2.MObject) -> None:
    om2.MFnPlugin(plugin)
    try:
        _remove_menu()
    except Exception as exc:
        print(f"[Blendkit] Menu removal error: {exc}")

    try:
        from bk_maya.core import scene_assets

        scene_assets.unregister_callbacks()
    except Exception as exc:
        print(f"[Blendkit] Scene-save callback removal error: {exc}")

    # Leave the shared Client, then stop the process we spawned (if any).
    try:
        from bk_maya.core import client_lib

        client_lib.unsubscribe()
        client_lib.shutdown()
    except Exception as exc:
        print(f"[Blendkit] Client shutdown error: {exc}")

    # Leave the placement_locator plug-in loaded - it has its own
    # uninitializePlugin which will run when Maya itself unloads it (or
    # when the user does `cmds.unloadPlugin("placement_locator")`).  We do
    # NOT force-unload here because the user may unload Blendkit while
    # still using the locator.

    print("[Blendkit] Plugin uninitialized.")
