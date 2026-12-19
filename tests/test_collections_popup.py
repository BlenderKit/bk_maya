"""Drop-down of collections, using real Qt widgets when a Qt binding is available."""

import os
import time
import unittest
from unittest.mock import patch

from bk_maya.core import collection_membership as membership

from .test_collection_membership import FakeServer

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from qtpy.QtWidgets import QApplication, QWidget

    from bk_maya.ui.collections_popup import open_collections
except ImportError:
    open_collections = None


@unittest.skipIf(open_collections is None, "Maya and a Qt binding are required")
class CollectionsPopupTest(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.server = FakeServer()
        patcher = patch.object(membership, "_send", self.server.send)
        patcher.start()
        self.addCleanup(patcher.stop)
        membership.clear_cache()

    def _wait(self, condition):
        for _ in range(200):
            self.app.processEvents()
            time.sleep(0.01)
            if condition():
                return
        self.fail("timed out waiting for the list")

    def _open(self):
        anchor = QWidget()
        self.addCleanup(anchor.deleteLater)
        popup = open_collections({"name": "Rope", "assetBaseId": "a1"}, anchor)
        self.counts = []
        popup.counted.connect(self.counts.append)
        self.addCleanup(popup.close)
        self._wait(lambda: popup.rows)
        return popup

    def _shown(self, popup):
        return [(row.text(), row.entry["count"], row.isChecked()) for row in popup.rows]

    def test_clicking_rows_adds_and_removes_the_asset(self):
        popup = self._open()
        self.assertEqual(self._shown(popup), [("Ropes", 2, True), ("ships", 0, False)])
        popup.rows[1].click()
        self._wait(lambda: self._shown(popup)[1] == ("ships", 1, True))
        popup.rows[0].click()
        self._wait(lambda: self._shown(popup)[0] == ("Ropes", 1, False))
        self.assertEqual(self.server.collections["ropes"]["assets"], ["a2"])
        self.assertEqual((self.counts[0], max(self.counts), self.counts[-1]), (1, 2, 1))

    def test_refused_change_is_unticked_and_explained(self):
        popup = self._open()
        self.server.refuse = "Too many assets."
        row = popup.rows[1]
        row.click()
        self._wait(lambda: popup.rows[1] is not row)
        self.assertFalse(popup.rows[1].isChecked())
        self.assertIn("Too many assets.", popup.status.text())

    def test_create_needs_a_name_and_ticks_the_new_collection(self):
        popup = self._open()
        popup.new_title.setText("  ")
        self.assertFalse(popup.create_button.isEnabled())
        popup.new_title.setText("Castle")
        popup.create_button.click()
        self._wait(lambda: len(popup.rows) == 3)
        self.assertIn(("Castle", 1, True), self._shown(popup))

    def test_long_lists_can_be_filtered(self):
        for index in range(20):
            self.server.collections[f"c{index}"] = {"title": f"Set {index}", "assets": [], "revision": 1}
        popup = self._open()
        self.assertFalse(popup.filter.isHidden())
        popup.filter.setText("SET 1")
        shown = [row.text() for row in popup.rows if not row.isHidden()]
        self.assertEqual(len(shown), 11)
        self.assertTrue(all(title.startswith("Set 1") for title in shown))

    def test_preloaded_list_opens_at_once(self):
        popup = self._open()
        popup.close()
        anchor = QWidget()
        self.addCleanup(anchor.deleteLater)
        again = open_collections({"assetBaseId": "a1"}, anchor)
        self.addCleanup(again.close)
        self.assertEqual(len(again.rows), 2)
        self.assertTrue(again.status.isHidden())

    def test_list_loaded_before_a_change_was_saved_keeps_the_tick(self):
        popup = self._open()
        stale = membership.load("a1", popup._api_key)
        popup.rows[1].click()
        popup._loaded(stale, "")
        self.assertEqual([row.isChecked() for row in popup.rows], [True, True])
        self._wait(lambda: not popup._pending)
        self.assertEqual([row.isChecked() for row in popup.rows], [True, True])
