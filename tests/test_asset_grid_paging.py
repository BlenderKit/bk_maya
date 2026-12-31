"""Loading of further pages in the asset grid, using real Qt widgets when Maya's runtime is available."""

from __future__ import annotations

import importlib
import os
import time
import unittest
from unittest.mock import patch

TOTAL = 10000


class AssetGridPagingTest(unittest.TestCase):
    """The grid keeps loading pages until the panel is full and while the user scrolls."""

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
        self.pages = []
        self.repeated_pages = set()
        self.last_page = None
        for target, name, kwargs in (
            (self.ui.bk_search, "search", {"side_effect": self._search}),
            (self.ui._cover_pool, "submit", {}),
        ):
            patcher = patch.object(target, name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.grid = self.ui.AssetGrid()
        self.addCleanup(self.grid.deleteLater)
        self.bar = self.grid._scroll.verticalScrollBar()

    def _search(self, *, on_results, next_url="", **_kwargs):
        page = int(next_url or 1)
        self.pages.append(page)
        source = page - 1 if page in self.repeated_pages else page
        assets = [{"assetBaseId": f"{source}-{i}", "assetType": "model"} for i in range(self.ui.PAGE_SIZE)]
        following = "" if page == self.last_page else str(page + 1)
        self.ui.QTimer.singleShot(5, lambda: on_results(assets, TOTAL, following))

    def _settle(self, seconds=0.4):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.002)

    def _open(self, columns, height):
        self._resize(columns, height)
        self.grid.show()
        self.grid.start_search("", "model")
        self._settle()

    def _resize(self, columns, height):
        self.grid.resize(40 + columns * (self.grid._tile_w() + self.ui.GRID_SPACING), height)

    def _content_height(self, rows):
        return 8 + rows * (self.grid._tile_w() + 28) + (rows - 1) * self.ui.GRID_SPACING

    def test_content_slightly_taller_than_the_panel_loads_more(self):
        """Two pages in seven columns are seven rows; the panel is 8 px shorter."""
        self._open(7, self._content_height(7) - 8)
        self.assertEqual(self.pages, [1, 2, 3])

    def test_enlarging_the_panel_loads_more(self):
        """No scrolling is possible or needed after the panel grows."""
        self._open(3, 500)
        self.assertEqual(self.pages, [1])
        self._resize(7, 1500)
        self._settle(0.8)
        self.assertGreater(self.bar.maximum(), 0)
        self.assertGreater(len(self.pages), 2)

    def test_page_without_new_assets_is_skipped(self):
        """A page that repeats known assets does not end the list."""
        self.repeated_pages = {2}
        self._open(7, 1500)
        self.assertEqual(self.pages[:3], [1, 2, 3])

    def test_last_page_ends_the_list(self):
        """Without a next page nothing is requested again."""
        self.last_page = 1
        self._open(7, 1500)
        self.assertEqual(self.pages, [1])

    def test_loading_stops_when_the_panel_is_full(self):
        """Pages below the visible area wait until the user scrolls to them."""
        self._open(3, 500)
        self._settle()
        self.assertEqual(self.pages, [1])
        self.bar.setValue(self.bar.maximum())
        self._settle()
        self.assertEqual(self.pages, [1, 2])

    def test_wheel_scrolling_reaches_the_end(self):
        """The eased movement does not stall a few pixels before its target."""
        self.last_page = 1
        self._open(3, 500)
        self.grid._scroll._target = float(self.bar.maximum())
        self.grid._scroll._anim.start()
        self._settle(1.5)
        self.assertEqual(self.bar.value(), self.bar.maximum())
        self.assertFalse(self.grid._scroll._anim.isActive())


if __name__ == "__main__":
    unittest.main()
