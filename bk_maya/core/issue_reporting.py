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
