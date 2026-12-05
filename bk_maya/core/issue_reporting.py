"""Open GitHub issue forms for users to review and submit in their browser."""

from __future__ import annotations

import platform
import webbrowser
from urllib.parse import urlencode

from .. import _version

ISSUES_URL = "https://github.com/BlenderKit/bk_maya/issues/new"


def bug_report_url(maya_version: str) -> str:
    """Build a bug report URL with basic, non-secret environment information.

    Args:
        maya_version: Version reported by Maya.

    Returns:
        URL to the GitHub bug report form with environment fields filled in.
    """
    params = {
        "template": "bug-report.yaml",
        "blendkit_version": _version.get_version(),
        "maya_version": maya_version,
        "operating_system": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python_version": platform.python_version(),
    }
    return f"{ISSUES_URL}?{urlencode(params)}"


def feature_request_url() -> str:
    """Return the GitHub feature request form URL."""
    return f"{ISSUES_URL}?{urlencode({'template': 'feature-request.yaml'})}"


def _open_url(url: str) -> None:
    """Open an issue form or raise an error if no browser could be launched."""
    if not webbrowser.open_new_tab(url):
        raise RuntimeError(f"Could not open the browser. Open this URL manually: {url}")


def open_bug_report() -> None:
    """Open a prefilled bug report for the user to review and submit."""
    import maya.cmds as cmds

    _open_url(bug_report_url(cmds.about(version=True)))


def open_feature_request() -> None:
    """Open a feature request for the user to complete and submit."""
    _open_url(feature_request_url())


def environment_info(maya_version: str, client_version: str = "", client_log: str = "") -> str:
    """Plain-text environment summary for the Support tab and bug reports.

    Args:
        maya_version: Version reported by Maya.
        client_version: Bundled Blendkit Client version.
        client_log: Path of the Client log file.

    Returns:
        One ``Name: value`` line per item; no credentials or personal data.
    """
    lines = [
        f"Blendkit for Maya: {_version.get_version()}",
        f"Maya: {maya_version or 'unknown'}",
        f"Python: {platform.python_version()}",
        f"Operating system: {platform.system()} {platform.release()} ({platform.machine()})",
    ]
    if client_version:
        lines.append(f"Blendkit Client: {client_version}")
    if client_log:
        lines.append(f"Client log: {client_log}")
    return "\n".join(lines)
