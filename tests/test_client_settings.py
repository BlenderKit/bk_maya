"""Client settings report reconciliation without Maya."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bk_maya.api import client as api
from bk_maya.core import client_lib, client_settings, global_vars
from bk_maya.core.prefs import _Prefs


class ClientSettingsTest(unittest.TestCase):
    def setUp(self):
        self.prefs = _Prefs()
        self._patch(client_settings._prefs_mod, "prefs", self.prefs)
        self.save = self._patch(self.prefs, "save")
        self.publish = self._patch(client_lib, "set_shared_settings")
        self._patch(client_settings, "_maybe_offer_local_blender")
        self._patch(client_settings, "_applied_revision", -1)
        self._patch(client_settings, "_applied_version", None)
        self._patch(client_settings, "_last_snapshot", {})
        self._patch(client_settings, "_listeners", [])
        self._patch(global_vars, "SERVER", "https://www.blendkit.com")

    def _patch(self, target, name, *args, **kwargs):
        patcher = patch.object(target, name, *args, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def dispatch(self, revision, shared, version="1.13"):
        client_lib.dispatch_tasks(
            [
                {
                    "task_type": "settings",
                    "status": "finished",
                    "result": {
                        "version": version,
                        "revision": revision,
                        "shared": shared,
                    },
                }
            ],
        )

    def test_report_updates_server_and_usage_without_echo(self):
        self.dispatch(1, {"server": " https://devel.example.test/ ", "usage_data_opt_out": True})
        self.assertEqual(global_vars.SERVER, "https://devel.example.test")
        self.assertFalse(self.prefs.send_usage_data)
        self.assertTrue(api.build_search_url().startswith("https://devel.example.test/api/v1/search/"))
        with patch.object(api, "_request", return_value={}) as request:
            api.refresh_tokens("refresh")
            self.assertEqual(request.call_args.args[1], "https://devel.example.test/o/token/")
        self.dispatch(1, {"server": "https://devel.example.test", "usage_data_opt_out": True})
        self.save.assert_called_once_with()
        self.publish.assert_not_called()

    def test_invalid_server_does_not_block_usage_and_new_version_is_applied(self):
        self.dispatch(10, {"server": "https://example.test?bad=1", "usage_data_opt_out": True})
        self.assertEqual(global_vars.SERVER, "https://www.blendkit.com")
        self.assertFalse(self.prefs.send_usage_data)
        self.dispatch(1, {"server": "https://other.example.test", "usage_data_opt_out": False}, version="1.14")
        self.assertEqual(global_vars.SERVER, "https://other.example.test")
        self.assertTrue(self.prefs.send_usage_data)
        self.assertEqual(self.save.call_count, 2)
        self.publish.assert_not_called()

    def test_server_only_and_invalid_usage(self):
        self.dispatch(1, {"server": "https://example.test"})
        self.dispatch(2, {"usage_data_opt_out": "false"})
        self.assertEqual(global_vars.SERVER, "https://example.test")
        self.assertTrue(self.prefs.send_usage_data)
        self.save.assert_not_called()

    def test_usage_preference_round_trips(self):
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / "prefs.json")
            with patch("bk_maya.core.prefs._prefs_path", return_value=path):
                preferences = _Prefs(send_usage_data=False)
                preferences.save()
                loaded = _Prefs()
                loaded.load()
                self.assertFalse(loaded.send_usage_data)


if __name__ == "__main__":
    unittest.main()
