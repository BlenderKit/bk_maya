"""Tests for the Blender add-on parity features (no Maya or Qt required)."""

import json
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, unquote, urlsplit

from bk_maya.api import client as api
from bk_maya.core import auth, categories, client_lib, feedback, issue_reporting, scene_assets
from bk_maya.core import search as bk_search
from bk_maya.core.prefs import _Prefs


class LaunchArgumentsTest(unittest.TestCase):
    def _args(self, **prefs):
        p = _Prefs(**prefs)
        with patch.object(p, "global_dir_resolved", return_value="/data/bk"):
            args = client_lib.launch_arguments("client.exe", "62485", p)
        return dict(zip(args[1::2], args[2::2]))

    def test_passes_blender_options(self):
        args = self._args(trusted_ca_certs="/ca.pem")
        self.assertEqual(args["--global_dir"], "/data/bk")
        self.assertEqual(args["--proxy_which"], "SYSTEM")
        self.assertEqual(args["--proxy_address"], "")
        self.assertEqual(args["--trusted_ca_certs"], "/ca.pem")
        self.assertEqual(args["--ssl_context"], "ENABLED")
        self.assertEqual(args["--software"], "Maya")
        self.assertEqual(args["--pid"], str(client_lib.get_app_id()))

    def test_custom_proxy_and_disabled_ssl(self):
        args = self._args(proxy_which="CUSTOM", proxy_address="http://proxy:8080", ssl_verification=False)
        self.assertEqual(args["--proxy_which"], "CUSTOM")
        self.assertEqual(args["--proxy_address"], "http://proxy:8080")
        self.assertEqual(args["--ssl_context"], "DISABLED")

    def test_proxy_address_ignored_without_custom_and_bad_mode_falls_back(self):
        args = self._args(proxy_which="bogus", proxy_address="http://proxy:8080")
        self.assertEqual(args["--proxy_which"], "SYSTEM")
        self.assertEqual(args["--proxy_address"], "")


class PollingTest(unittest.TestCase):
    def test_poll_slows_after_idle_polls(self):
        self.assertEqual(client_lib.poll_interval_ms(0), client_lib.ACTIVE_POLL_MS)
        self.assertEqual(client_lib.poll_interval_ms(client_lib.IDLE_AFTER_POLLS), client_lib.IDLE_POLL_MS)

    def test_post_requests_mark_activity(self):
        client_lib.consume_activity()
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b""
        with patch.object(client_lib.urllib.request, "urlopen", return_value=response):
            client_lib.post("/ratings/get_rating", {"asset_id": "v1"}, "key")
        self.assertTrue(client_lib.consume_activity())
        self.assertFalse(client_lib.consume_activity())

    def test_requests_carry_token_of_the_client(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(client_lib.urllib.request, "urlopen") as urlopen,
            patch.object(
                client_lib, "token_paths", lambda port: [os.path.join(directory, f"{name}{port}") for name in "ab"]
            ),
        ):
            urlopen.return_value.__enter__.return_value.read.return_value = b""
            client_lib.consume_activity()
            for name, token in ((None, None), ("b", "fallback"), ("a", "new")):
                if name:
                    with open(os.path.join(directory, f"{name}1234"), "w", encoding="utf-8") as file:
                        file.write(token)
                client_lib._http_request("POST", "http://127.0.0.1:1234/v1.14/report", body={})
                request = urlopen.call_args.args[0]
                self.assertEqual(request.get_header(client_lib.TOKEN_HEADER.capitalize()), token)
        self.assertFalse(client_lib.consume_activity())  # Polling reports is not an activity.

    def test_post_merges_report_data(self):
        with patch.object(client_lib, "_http_request") as request:
            client_lib.get_comments("base-1", "key")
        method, url = request.call_args.args[:2]
        body = request.call_args.kwargs["body"]
        self.assertEqual((method, url.rsplit("/", 2)[-2:]), ("POST", ["comments", "get_comments"]))
        self.assertEqual((body["asset_id"], body["api_key"], body["software"]), ("base-1", "key", "Maya"))

    def test_usage_report_body(self):
        with patch.object(client_lib, "_http_request") as request:
            client_lib.report_usages({"scene": "s"}, "key")
        self.assertTrue(request.call_args.args[1].endswith("/report_usages"))
        self.assertEqual(request.call_args.kwargs["body"]["report"], {"scene": "s"})


class SharedLoginTest(unittest.TestCase):
    def _write(self, data):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "preferences.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.addCleanup(os.remove, path)
        return path

    def test_loads_blender_login(self):
        path = self._write({"api_key": "a", "api_key_refresh": "r", "api_key_timeout": 2000})
        self.assertEqual(
            auth.load_blender_tokens(path, now=1000),
            {"access_token": "a", "refresh_token": "r", "expires_at": 2000.0},
        )

    def test_expired_without_refresh_or_malformed_is_ignored(self):
        self.assertEqual(auth.load_blender_tokens(self._write({"api_key": "a", "api_key_timeout": 5}), now=10), {})
        self.assertEqual(auth.load_blender_tokens(self._write({"api_key": 3}), now=10), {})
        self.assertEqual(auth.load_blender_tokens(self._write([1, 2]), now=10), {})
        self.assertEqual(auth.load_blender_tokens(os.path.join(tempfile.gettempdir(), "missing.json")), {})

    def test_authorize_url_and_signup(self):
        url = auth.authorize_url("https://www.blendkit.com/", "62485", "st", "ch", "123")
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["system_id"], ["123"])
        self.assertEqual(query["redirect_uri"], ["http://localhost:62485/consumer/exchange/"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        signup = auth.authorize_url("https://www.blendkit.com", "62485", "st", "ch", "123", signup=True)
        self.assertTrue(signup.startswith("https://www.blendkit.com/accounts/register/?next="))
        self.assertEqual(unquote(signup.split("next=", 1)[1]), urlsplit(url).path + "?" + urlsplit(url).query)

    def test_system_id_reads_client_file(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "client"))
            with open(os.path.join(root, "client", "system_id"), "w", encoding="utf-8") as fh:
                fh.write("4242\n")
            self.assertEqual(auth.system_id(root), "4242")

    def test_logout_broadcast_clears_session(self):
        listener = MagicMock()
        auth.add_login_listener(listener)
        self.addCleanup(auth.remove_login_listener, listener)
        with (
            patch.object(auth, "_tokens", {"access_token": "a"}),
            patch.object(auth.secret_store, "delete_secret"),
            patch.object(auth.secret_store, "get_secret", return_value=""),
            patch.object(auth, "_import_blender_login", return_value={}),
            patch.object(auth, "_legacy_token_file", return_value=os.path.join(tempfile.gettempdir(), "none")),
        ):
            client_lib.dispatch_tasks([{"task_type": "oauth2/logout", "status": "finished"}])
            self.assertFalse(auth.is_logged_in())
        listener.assert_called_once()


TREE = [
    {
        "slug": "model",
        "children": [{"slug": "furniture", "name": "Furniture", "children": [{"slug": "chair", "name": "Chair"}]}],
    }
]


class CategoriesAndSearchTest(unittest.TestCase):
    TREE = TREE

    def test_asset_categories(self):
        self.assertEqual(
            categories.asset_categories(self.TREE, "model"), [("Furniture", "furniture"), ("    Chair", "chair")]
        )
        self.assertEqual(categories.asset_categories(self.TREE, "hdr"), [])
        self.assertEqual(categories.search_slug("model"), "")

    def test_bundled_categories_and_update_task(self):
        self.assertTrue(categories.categories())
        with patch.object(categories, "_categories", []):
            listener = MagicMock()
            categories.add_listener(listener)
            self.addCleanup(categories.remove_listener, listener)
            client_lib.dispatch_tasks([{"task_type": "categories_update", "status": "finished", "result": self.TREE}])
            self.assertEqual(categories.categories(), self.TREE)
        listener.assert_called_once()

    def test_category_search_url(self):
        url = api.build_search_url(asset_type="model", extra_params={"category_subtree": "chair"})
        query = unquote(parse_qs(urlsplit(url).query)["query"][0])
        self.assertIn("category_subtree:chair", query)
        self.assertIn("order:-score,_score", query)
        keyword = unquote(parse_qs(urlsplit(api.build_search_url(query="oak", extra_params={})).query)["query"][0])
        self.assertIn("order:_score", keyword)
        root = api.build_search_url(asset_type="model", extra_params={"category_subtree": "model"})
        self.assertNotIn("category_subtree", root)

    def test_parse_clipboard(self):
        self.assertEqual(
            bk_search.parse_clipboard("asset_base_id:1a-2b asset_type:hdr"), ("hdr", "asset_base_id:1a-2b")
        )
        self.assertIsNone(bk_search.parse_clipboard("hello"))
        self.assertIsNone(bk_search.parse_clipboard("asset_base_id:1 asset_type:brush"))
        self.assertIsNone(bk_search.parse_clipboard("asset_base_id:1;rm asset_type:model"))

    def test_search_history(self):
        history = bk_search.SearchHistory()
        self.assertFalse(history.can_back())
        history.push("oak", "model")
        history.push("oak", "model")
        history.push("tile", "material")
        self.assertEqual(history.back(), ("oak", "model"))
        self.assertIsNone(history.back())
        history.push("sky", "hdr")
        self.assertFalse(history.can_forward())
        self.assertEqual(history.back(), ("oak", "model"))
        self.assertEqual(history.forward(), ("sky", "hdr"))


class FeedbackTest(unittest.TestCase):
    def setUp(self):
        self.events = []
        feedback.add_listener(lambda kind, key: self.events.append((kind, key)))
        self.addCleanup(feedback._listeners.clear)

    def test_rating_and_comment_tasks(self):
        client_lib.dispatch_tasks(
            [
                {
                    "task_type": "ratings/get_rating",
                    "status": "finished",
                    "data": {"asset_id": "v1"},
                    "result": {"results": [{"ratingType": "quality", "score": 8}, {"ratingType": "x", "score": 1}]},
                },
                {
                    "task_type": "comments/get_comments",
                    "status": "finished",
                    "data": {"asset_id": "b1"},
                    "result": {"results": [{"comment": "Nice"}]},
                },
                {"task_type": "ratings/get_not_used_reasons", "status": "finished", "result": [{"id": 3}, {}]},
            ]
        )
        self.assertEqual(feedback.ratings["v1"], {"quality": 8.0})
        self.assertEqual(feedback.comments["b1"], [{"comment": "Nice"}])
        self.assertEqual(feedback.not_used_reasons, [{"id": 3}])
        self.assertEqual(self.events, [("rating", "v1"), ("comments", "b1"), ("reasons", "")])

    def test_send_requires_login_and_valid_type(self):
        with patch.object(feedback.auth, "get_api_key", return_value=""):
            with self.assertRaises(RuntimeError):
                feedback.send_rating("v1", "quality", 5)
            with self.assertRaises(ValueError):
                feedback.send_rating("v1", "stars", 5)
        with self.assertRaises(ValueError):
            feedback.post_comment("b1", "   ")

    def test_send_rating_goes_through_client(self):
        with (
            patch.object(feedback.auth, "get_api_key", return_value="key"),
            patch.object(feedback.client_lib, "send_rating") as send,
        ):
            feedback.send_rating("v1", "working_hours", 3)
        send.assert_called_once_with("v1", "working_hours", 3.0, "key")
        self.assertEqual(feedback.ratings["v1"]["working_hours"], 3.0)

    def test_error_message_is_reported(self):
        client_lib.dispatch_tasks([{"task_type": "comments/create_comment", "status": "error", "message": "No"}])
        self.assertIn(("message", "No"), self.events)


class SceneAssetsTest(unittest.TestCase):
    def setUp(self):
        scene_assets._last_reports.clear()

    def test_report_format_and_heartbeat(self):
        report = scene_assets.build_report("scene", "save", {"b": 2, "a": 1}, now=0)
        self.assertEqual(
            report,
            {
                "scene": "scene",
                "event": "save",
                "assetusageSet": [
                    {"asset": "a", "usageCount": 1, "proximitySet": []},
                    {"asset": "b", "usageCount": 2, "proximitySet": []},
                ],
            },
        )
        self.assertIsNone(scene_assets.build_report("scene", "save", {"b": 2, "a": 1}, now=10))
        self.assertIsNotNone(scene_assets.build_report("scene", "save", {"a": 1}, now=20))
        self.assertIsNotNone(scene_assets.build_report("scene", "save", {"a": 1}, now=20 + 3600))
        self.assertIsNone(scene_assets.build_report("", "save", {"a": 1}))

    def test_asset_attributes(self):
        attrs = scene_assets.asset_attributes({"assetBaseId": "b", "id": "v", "assetType": "hdr"}, "2048", "/x.exr")
        self.assertEqual(attrs[scene_assets.ATTR_BASE_ID], "b")
        self.assertEqual(attrs[scene_assets.ATTR_VERSION_ID], "v")
        self.assertEqual(attrs[scene_assets.ATTR_RESOLUTION], "2048")
        self.assertEqual(json.loads(attrs[scene_assets.ATTR_DATA])["assetType"], "hdr")

    def test_report_usage_respects_opt_out(self):
        with (
            patch("bk_maya.core.prefs.prefs", _Prefs(send_usage_data=False)),
            patch.object(scene_assets, "collect_present_assets") as collect,
        ):
            self.assertFalse(scene_assets.report_usage())
        collect.assert_not_called()


def _load_download():
    runner = types.ModuleType("bk_maya.core.blender_runner")
    for name in ("MIN_BLENDER_MAJOR", "BlenderJob", "find_blender_executable"):
        setattr(runner, name, MagicMock())
    runner.query_blender_version = runner.version_meets_min = MagicMock()
    with patch.dict(sys.modules, {"bk_maya.core.blender_runner": runner}):
        sys.modules.pop("bk_maya.core.download", None)
        from bk_maya.core import download
    return download


class DownloadMessageTest(unittest.TestCase):
    def test_failure_message_names_asset_and_step(self):
        download = _load_download()
        self.addCleanup(sys.modules.pop, "bk_maya.core.download", None)
        self.assertEqual(
            download.failure_message({"name": "Oak"}, "Generating USD:", "boom"),
            "Could not bring in 'Oak' while generating USD: boom",
        )
        self.assertEqual(download.failure_message({}, "", "boom"), "Could not bring in 'asset': boom")


class UsdMaterialImportTest(unittest.TestCase):
    def setUp(self):
        self.download = _load_download()
        self.addCleanup(sys.modules.pop, "bk_maya.core.download", None)

    def test_preview_surface_is_read_first(self):
        # mayaUSD's MaterialX reader drops metallic / roughness / normal maps.
        self.assertEqual(self.download._USD_SHADING_MODES[0], ("useRegistry", "UsdPreviewSurface"))
        self.assertIn(("useRegistry", "MaterialX"), self.download._USD_SHADING_MODES)

    def test_data_maps_are_told_apart_from_colour_maps(self):
        is_data = self.download.is_data_map
        self.assertTrue(is_data(["Boot_Surface.specularRoughness"]))
        self.assertTrue(is_data(["Body_Surface.opacityR", "Body_Surface.opacityG"]))
        self.assertFalse(is_data(["Boot_Surface.baseColor"]))
        self.assertFalse(is_data(["Boot_Surface.baseColor", "Boot_Surface.metalness"]))
        self.assertFalse(is_data([]))

    def test_data_maps_set_to_raw(self):
        connections = {
            "rough": ["Boot_Surface.specularRoughness"],
            "color": ["Boot_Surface.baseColor"],
        }
        fake_cmds = MagicMock()
        fake_cmds.listConnections.side_effect = lambda node, **_kw: connections[node]
        with patch.object(self.download, "cmds", fake_cmds):
            self.assertEqual(self.download.set_data_maps_raw(["rough", "color"]), 1)
        fake_cmds.setAttr.assert_any_call("rough.colorSpace", "Raw", type="string")
        touched = {c.args[0].split(".", 1)[0] for c in fake_cmds.setAttr.call_args_list}
        self.assertEqual(touched, {"rough"})


class StaleExportTest(unittest.TestCase):
    def setUp(self):
        path = os.path.join(os.path.dirname(__file__), os.pardir, "bk_maya", "scripts", "bg_download.py")
        import importlib.util

        spec = importlib.util.spec_from_file_location("bk_test_bg_download", path)
        self.bg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.bg)
        self.dir = tempfile.mkdtemp()
        self.usd = os.path.join(self.dir, "oak_2K_1.usd")

    def _write(self, name, text="x"):
        with open(os.path.join(self.dir, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_unstamped_cache_is_discarded(self):
        self._write("oak_2K_1.usd")
        self._write("oak_2K_1.usda")
        self.assertTrue(self.bg.discard_stale_export(self.usd))
        self.assertEqual(os.listdir(self.dir), [])

    def test_old_stamp_is_discarded_current_one_kept(self):
        self._write("oak_2K_1.usd")
        self._write("oak_2K_1.export.json", '{"export_format_version": 1}')
        self.assertTrue(self.bg.discard_stale_export(self.usd))
        self._write("oak_2K_1.usd")
        self._write("oak_2K_1.export.json", json.dumps({"export_format_version": self.bg.EXPORT_FORMAT_VERSION}))
        self.assertFalse(self.bg.discard_stale_export(self.usd))
        self.assertTrue(os.path.isfile(self.usd))

    def test_nothing_cached(self):
        self.assertFalse(self.bg.discard_stale_export(self.usd))

    def test_download_needs_client(self):
        args = os.path.join(self.dir, "args.json")
        self._write("args.json", json.dumps({"asset_data": {"id": "v1"}, "out_usd": self.usd}))
        with patch.object(self.bg.sys, "argv", ["blender", "--", args]), patch.object(self.bg, "error") as error:
            self.assertEqual(self.bg.main(), 1)
        self.assertIn("Client is not running", error.call_args.args[0])


class AssetCacheTest(unittest.TestCase):
    ASSET = {"id": "v-1", "assetBaseId": "b1", "assetType": "model", "name": "Old Oak Tree With Leaves"}  # noqa: RUF012

    def setUp(self):
        self.download = _load_download()
        self.addCleanup(sys.modules.pop, "bk_maya.core.download", None)
        self.dir = tempfile.mkdtemp()
        patcher = patch.object(type(self.download.prefs), "global_dir_resolved", lambda _self: self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_folder_matches_client_layout(self):
        self.assertEqual(
            self.download.asset_cache_dir(self.ASSET), os.path.join(self.dir, "models", "old-oak-tree-wit_v-1")
        )
        self.assertEqual(
            self.download.asset_cache_dir({"id": "v1", "assetType": "hdri", "name": "Sky"}),
            os.path.join(self.dir, "hdrs", "sky_v1"),
        )

    def test_unknown_type_or_id_is_refused(self):
        for change in ({"assetType": "other/type"}, {"id": "../v1"}, {"id": "a b"}, {"id": "v1\n"}):
            with self.assertRaises(ValueError):
                self.download.asset_cache_dir({**self.ASSET, **change})

    def test_invalid_assets_do_not_start(self):
        for change in ({"id": "../v1"}, {"id": "../v1", "assetType": "hdr"}):
            with (
                patch.object(self.download, "cmds", MagicMock()),
                patch.object(self.download, "BlenderJob") as job,
                patch.object(self.download, "find_blender_executable") as find,
                patch.object(self.download._DownloadController, "_cancel_action") as cancel,
            ):
                controller = self.download._DownloadController({**self.ASSET, **change}, (0, 0, 0), 0.0)
                self.assertFalse(controller.start())
            cancel.assert_called_once()
            find.assert_not_called()
            job.return_value.start.assert_not_called()
        self.assertEqual(os.listdir(self.dir), [])

    def test_key_is_passed_in_environment(self):
        with (
            patch.object(self.download, "BlenderJob") as job,
            patch.object(self.download, "find_blender_executable", return_value="blender"),
            patch.object(self.download, "query_blender_version", return_value=(5, 2, 0)),
            patch.object(self.download.auth, "get_api_key", return_value="test-key"),
            patch.object(client_lib, "ensure_running", return_value="62485"),
        ):
            controller = self.download._DownloadController(self.ASSET, (0, 0, 0), 0.0)
            controller.start()
        self.assertEqual(job.return_value.start.call_args.kwargs["extra_env"], {"BLENDKIT_API_KEY": "test-key"})
        with open(controller.args_path, encoding="utf-8") as fh:
            self.assertNotIn("test-key", fh.read())

    def test_hdri_download_sends_client_token(self):
        token = os.path.join(self.dir, "token")
        with open(token, "w", encoding="utf-8") as fh:
            fh.write("client-token")
        from bk_maya.scripts import bg_download

        replies = [json.dumps({"can_download": True, "download_url": "https://assets.blendkit.com/sky.exr"}), ""]
        requests = []

        def _open(request, timeout=None):
            requests.append(request)
            reply = MagicMock()
            reply.__enter__.return_value.read.return_value = replies.pop(0).encode()
            return reply

        with patch.object(self.download, "BlenderJob"):
            controller = self.download._DownloadController({**self.ASSET, "assetType": "hdr"}, (0, 0, 0), 0.0)
        controller.work_dir = self.dir
        with (
            patch.object(bg_download.urllib.request, "urlopen", _open),
            patch.object(controller, "_main_thread", lambda fn: fn()),
            patch.object(controller, "_hdri_downloaded") as done,
            patch.object(controller, "_hdri_failed") as failed,
        ):
            controller._hdri_worker("http://127.0.0.1:62485", "Sky", [token])
        failed.assert_not_called()
        done.assert_called_once()
        self.assertEqual([r.get_header("Blendkit-client-token") for r in requests], ["client-token"] * 2)


class EnvironmentInfoTest(unittest.TestCase):
    def test_environment_info(self):
        text = issue_reporting.environment_info("2027", "v1.13.15", "/log.txt")
        self.assertIn("Maya: 2027", text)
        self.assertIn("Blendkit Client: v1.13.15", text)
        self.assertIn("Client log: /log.txt", text)


if __name__ == "__main__":
    unittest.main()
