"""Tests for issue form links and browser launch behavior."""

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from bk_maya.core import issue_reporting


class IssueReportingTest(unittest.TestCase):
    def test_bug_report_contains_encoded_environment_fields(self):
        with (
            patch.object(issue_reporting._version, "get_version", return_value="1.0.123-alpha"),
            patch.object(issue_reporting.platform, "system", return_value="Test OS"),
            patch.object(issue_reporting.platform, "release", return_value="1 & 2"),
            patch.object(issue_reporting.platform, "machine", return_value="x86_64"),
            patch.object(issue_reporting.platform, "python_version", return_value="3.9.7"),
        ):
            url = issue_reporting.bug_report_url("2023 & update")
        parsed = urlsplit(url)
        self.assertEqual(
            (parsed.scheme, parsed.netloc, parsed.path), ("https", "github.com", "/BlenderKit/bk_maya/issues/new")
        )
        self.assertEqual(
            parse_qs(parsed.query),
            {
                "template": ["bug-report.yaml"],
                "blendkit_version": ["1.0.123-alpha"],
                "maya_version": ["2023 & update"],
                "operating_system": ["Test OS 1 & 2 (x86_64)"],
                "python_version": ["3.9.7"],
            },
        )

    def test_bug_report_uses_maya_version_and_opens_browser(self):
        maya = types.ModuleType("maya")
        maya.__path__ = []
        cmds = types.ModuleType("maya.cmds")
        cmds.about = lambda **kwargs: "2027" if kwargs == {"version": True} else None
        maya.cmds = cmds
        with (
            patch.dict(sys.modules, {"maya": maya, "maya.cmds": cmds}),
            patch.object(issue_reporting.webbrowser, "open_new_tab", return_value=True) as open_tab,
        ):
            issue_reporting.open_bug_report()
        self.assertEqual(parse_qs(urlsplit(open_tab.call_args.args[0]).query)["maya_version"], ["2027"])

    def test_feature_request_opens_correct_form(self):
        with patch.object(issue_reporting.webbrowser, "open_new_tab", return_value=True) as open_tab:
            issue_reporting.open_feature_request()
        self.assertEqual(parse_qs(urlsplit(open_tab.call_args.args[0]).query), {"template": ["feature-request.yaml"]})

    def test_browser_failure_is_reported(self):
        with (
            patch.object(issue_reporting.webbrowser, "open_new_tab", return_value=False),
            self.assertRaisesRegex(RuntimeError, "Could not open the browser"),
        ):
            issue_reporting.open_feature_request()

    def test_plugin_menu_connects_issue_actions(self):
        maya = types.ModuleType("maya")
        maya.__path__ = []
        api = types.ModuleType("maya.api")
        api.__path__ = []
        openmaya = types.ModuleType("maya.api.OpenMaya")
        cmds = MagicMock()
        mel = MagicMock()
        cmds.menu.return_value = False
        maya.api = api
        api.OpenMaya = openmaya
        maya.cmds = cmds
        maya.mel = mel
        plugin_path = Path(__file__).resolve().parents[1] / "bk_maya" / "plugins" / "maya_plugin.py"
        with patch.dict(
            sys.modules,
            {"maya": maya, "maya.api": api, "maya.api.OpenMaya": openmaya, "maya.cmds": cmds, "maya.mel": mel},
        ):
            namespace = {"__name__": "test_menu_plugin", "__file__": str(plugin_path)}
            exec(compile(plugin_path.read_text(encoding="utf-8"), str(plugin_path), "exec"), namespace)  # noqa: S102
            namespace["_build_menu"]()
            commands = {
                call.kwargs.get("label"): call.kwargs.get("command")
                for call in cmds.menuItem.call_args_list
                if call.kwargs.get("label")
            }
            with (
                patch.object(issue_reporting, "open_bug_report") as report,
                patch.object(issue_reporting, "open_feature_request") as feature,
            ):
                exec(commands["Report a Bug…"], {})  # noqa: S102
                exec(commands["Request a Feature…"], {})  # noqa: S102
            report.assert_called_once_with()
            feature.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
