"""Tests for the Qt-free collections helpers and multi-type collection searches."""

import json
import os
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bk_maya.api import client as api
from bk_maya.core import asset_collections as collections
from bk_maya.core import global_vars


class CollectionUrlTest(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(global_vars, "SERVER", "https://example.test")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_list_url_has_scope_search_and_order(self):
        url = collections.list_url("bookmarked", "  sofa set ")
        parts = urlsplit(url)
        self.assertEqual(f"{parts.scheme}://{parts.netloc}{parts.path}", "https://example.test/api/v1/collections/")
        self.assertEqual(
            parse_qs(parts.query),
            {"scope": ["bookmarked"], "page_size": ["50"], "ordering": ["-modified"], "search": ["sofa set"]},
        )

    def test_list_url_rejects_unknown_scope(self):
        with self.assertRaises(ValueError):
            collections.list_url("others")

    def test_page_url_stays_on_configured_server(self):
        url = collections.page_url("https://evil.test/api/v1/collections/?page=2&scope=all")
        self.assertEqual(url, "https://example.test/api/v1/collections/?page=2&scope=all")

    def test_website_page(self):
        self.assertEqual(collections.page_on_website("abc"), "https://example.test/collections/abc/")


class CollectionDataTest(unittest.TestCase):
    def test_parse_listing(self):
        data = {
            "count": 3,
            "next": "https://example.test/api/v1/collections/?page=2",
            "results": [
                {"uuid": "u1", "title": "Sofas", "ownerName": "Ann", "itemCount": 2},
                {"uuid": "", "title": "broken"},
                {"uuid": "u2", "title": "", "itemCount": None},
            ],
        }
        results, total, next_url = collections.parse_listing(data)
        self.assertEqual([r["id"] for r in results], ["u1", "u2"])
        self.assertEqual(results[0]["assetType"], "collection")
        self.assertEqual(results[1]["name"], "Untitled collection")
        self.assertEqual(results[1]["itemCount"], 0)
        self.assertEqual((total, next_url), (3, "https://example.test/api/v1/collections/?page=2"))

    def test_tooltip(self):
        tip = collections.tooltip({"name": "Sofas", "itemCount": 1, "ownerName": "Ann", "description": "Soft"})
        self.assertEqual(tip, "Sofas\n1 asset\nby Ann\nSoft")

    def test_price_label(self):
        self.assertEqual(collections.price_label({"price": "9.5"}), "$9.50")
        self.assertEqual(collections.price_label({"price": 10}), "$10")
        self.assertEqual(collections.price_label({"price": 10, "owned": True}), "")
        self.assertEqual(collections.price_label({"price": None}), "")

    def test_cover_prefers_supported_types(self):
        preview = {
            "assets": [
                {"assetType": "brush", "thumbnailUrl": "https://x/brush.png"},
                {"assetType": "model", "thumbnailUrl": ""},
                {"assetType": "material", "thumbnailUrl": "https://x/mat.png"},
            ]
        }
        self.assertEqual(collections.cover_url(preview, ("model", "material")), "https://x/mat.png")
        self.assertEqual(collections.cover_url(preview, ("hdr",)), "https://x/brush.png")
        self.assertEqual(collections.cover_url({}, ("hdr",)), "")

    def test_fetch_cover_reuses_cached_file(self):
        with tempfile.TemporaryDirectory() as cache:
            cached = os.path.join(cache, "u1.png")
            with open(cached, "wb") as fh:
                fh.write(b"png")
            with patch.object(api, "_request") as request:
                self.assertEqual(collections.fetch_cover("u1", cache), cached)
            request.assert_not_called()

    def test_set_bookmark_accepts_empty_response(self):
        error = json.JSONDecodeError("Expecting value", "", 0)
        with patch.object(api, "_request", side_effect=error) as request:
            collections.set_bookmark("u1", False, "key")
        self.assertEqual(request.call_args.args[0], "DELETE")


class CollectionSearchUrlTest(unittest.TestCase):
    def test_search_url_accepts_several_types_and_collection_filter(self):
        url = api.build_search_url(
            asset_type="model,material,hdr", extra_params=collections.search_filters("u1"), page_size=24
        )
        self.assertIn("asset_type:model,material,hdr", url)
        self.assertIn("collection:u1", url)

    def test_search_url_rejects_unknown_types(self):
        with self.assertRaises(ValueError):
            api.build_search_url(asset_type="model,collection")
        with self.assertRaises(ValueError):
            api.build_search_url(asset_type="")


if __name__ == "__main__":
    unittest.main()
