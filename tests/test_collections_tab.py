"""Collections tab of the asset bar, using real Qt widgets when Maya's runtime is available."""

import importlib
import os
import time
import unittest
from unittest.mock import patch

from bk_maya.core.prefs import _Prefs

COLLECTIONS = [
    {"assetType": "collection", "id": "u1", "assetBaseId": "u1", "name": "Sofas", "itemCount": 3},
    {"assetType": "collection", "id": "u2", "assetBaseId": "u2", "name": "Lamps", "itemCount": 1},
]


class CollectionsTabTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        environment = patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
        environment.start()
        cls.addClassCleanup(environment.stop)
        try:
            cls.ui = importlib.import_module("bk_maya.ui.asset_bar")
        except ImportError as exc:
            raise unittest.SkipTest(f"Maya and a Qt binding are required: {exc}") from exc
        from qtpy.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.prefs = _Prefs()
        self._patch(self.ui, "prefs", self.prefs)
        self._patch(self.prefs, "save")
        self.search = self._patch(self.ui.bk_search, "search")
        self._patch(self.ui, "_ensure_poller")
        self.logged_in = self._patch(self.ui.auth, "is_logged_in", return_value=False)
        self._patch(self.ui.auth, "add_profile_listener")
        self._patch(self.ui.auth, "get_api_key", return_value="")
        self._patch(self.ui.bk_bookmarks, "add_listener")
        self._patch(self.ui._cover_pool, "submit")
        self.fetch = self._patch(self.ui.bk_collections, "fetch_listing", return_value=(list(COLLECTIONS), 2, ""))
        self.bar = self.ui.AssetBarWidget()
        self.addCleanup(self.bar.deleteLater)
        self.grid = self.bar._grid

    def _patch(self, target, name, *args, **kwargs):
        patcher = patch.object(target, name, *args, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def _wait(self, condition, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.app.processEvents()
            if condition():
                return
            time.sleep(0.01)
        self.fail("timed out waiting for the asset bar")

    def _select_collections_tab(self):
        for button in self.bar._search_bar._pill_group.buttons():
            if button.property("asset_type") == "collection":
                button.setChecked(True)

    def _populated_tiles(self):
        return [tile for tile in self.grid._tiles if not tile._is_placeholder]

    def test_tab_lists_collections_as_tiles(self):
        self.search.reset_mock()
        self._select_collections_tab()
        self._wait(lambda: len(self._populated_tiles()) == 2)

        self.search.assert_not_called()
        self.assertIn("scope=all", self.fetch.call_args.args[0])
        tiles = self._populated_tiles()
        self.assertTrue(all(isinstance(tile, self.ui.CollectionTile) for tile in tiles))
        self.assertEqual(tiles[0]._name.text(), "Sofas")
        self.assertTrue(self.grid._collection_header.isHidden())

    def test_cover_gets_the_curled_corner_with_the_count(self):
        from qtpy.QtGui import QColor, QPixmap

        cover = QPixmap(100, 100)
        cover.fill(QColor("#ff0000"))
        image = self.ui.paint_collection_corner(cover, 12).toImage()
        # The flap (top-left) is grey paper, the rest stays the cover.
        flap = QColor(image.pixel(3, 3))
        self.assertLess(abs(flap.red() - flap.green()), 40)
        self.assertEqual(QColor(image.pixel(80, 80)).name(), "#ff0000")
        self.assertTrue(self.grid._collection_header.isHidden())

    def test_opening_a_collection_searches_its_placeable_assets(self):
        self._select_collections_tab()
        self._wait(lambda: len(self._populated_tiles()) == 2)

        self._populated_tiles()[0].opened.emit(COLLECTIONS[0])

        request = self.search.call_args.kwargs
        self.assertEqual(request["asset_type"], "model,material,scene,hdr,printable")
        self.assertEqual(request["extra_filters"], {"collection": "u1"})
        self.assertFalse(self.grid._collection_header.isHidden())
        self.assertEqual(self.grid._collection_title.text(), "Sofas")

        # Searching within the open collection keeps the collection filter.
        self.bar._search_bar._input.setText("red")
        self.bar._search_bar._emit()
        request = self.search.call_args.kwargs
        self.assertEqual((request["query"], request["extra_filters"]), ("red", {"collection": "u1"}))

    def test_back_and_leaving_the_tab_close_the_collection(self):
        self._select_collections_tab()
        self._wait(lambda: len(self._populated_tiles()) == 2)
        self.bar._open_collection(COLLECTIONS[1])

        self.fetch.reset_mock()
        self.grid.back_to_collections_btn.click()
        self._wait(lambda: len(self._populated_tiles()) == 2)
        self.fetch.assert_called_once()
        self.assertIsNone(self.grid.open_collection)

        self.bar._open_collection(COLLECTIONS[1])
        self.bar._on_search("", "model")
        self.assertIsNone(self.grid.open_collection)
        request = self.search.call_args.kwargs
        self.assertEqual(request["asset_type"], "model")
        self.assertNotIn("collection", request["extra_filters"] or {})

    def test_collection_without_placeable_assets_says_so(self):
        self.bar._open_collection(COLLECTIONS[0])
        self.grid._on_results([], 0, "")
        self.assertEqual(self.grid._status_lbl.text(), "This collection has no assets that can be used in Maya.")

    def test_bookmarked_scope_needs_login(self):
        self.bar._filters._bookmarked.setChecked(True)
        self._select_collections_tab()
        self.app.processEvents()
        self.fetch.assert_not_called()
        self.assertEqual(self.grid._status_lbl.text(), "Log in to see your collections.")

        self.logged_in.return_value = True
        self.bar._on_filters_changed()
        self._wait(lambda: self.fetch.called)
        self.assertIn("scope=bookmarked", self.fetch.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
