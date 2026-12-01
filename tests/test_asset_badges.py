"""Asset access and status badges using Maya's Qt runtime."""

import importlib
import os
import unittest
from unittest.mock import patch


class AssetBadgesTest(unittest.TestCase):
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

    def tile(self, asset, width=128):
        tile = self.ui.AssetTile(width)
        self.addCleanup(tile.deleteLater)
        tile.populate(asset)
        return tile

    def test_access_labels_are_independent_of_download_permission(self):
        cases = (
            ({"isFree": True, "canDownload": False}, "Free", True),
            ({"isFree": False, "canDownload": False}, "Full Plan", True),
            ({"isFree": False, "canDownload": True}, "Full Plan", False),
            ({"isPrivate": True, "isFree": True, "canDownload": True}, "Private", False),
        )
        for asset, label, locked in cases:
            with self.subTest(asset=asset):
                tile = self.tile(asset)
                self.assertEqual(tile._access_label.text(), label)
                self.assertFalse(tile._access_label.isHidden())
                self.assertEqual(not tile._lock_badge.isHidden(), locked)

    def test_missing_access_data_is_not_mislabeled(self):
        tile = self.tile({"canDownload": False})
        self.assertTrue(tile._access_label.isHidden())
        self.assertFalse(tile._lock_badge.isHidden())

    def test_access_does_not_cover_thumbnail_badges_after_resize(self):
        tile = self.tile(
            {"isFree": False, "canDownload": False, "verificationStatus": "uploaded"},
        )
        tile.show()
        self.app.processEvents()
        self.assertEqual(tile._access_label.text(), "Full Plan")
        self.assertFalse(tile._vs_badge.isHidden())
        for width in (128, 64):
            tile.resize_to(width)
            self.app.processEvents()
            self.assertGreaterEqual(tile._access_label.y(), tile._thumb.geometry().bottom())
            self.assertTrue(tile.rect().contains(tile._access_label.geometry()))
            self.assertFalse(tile._vs_badge.geometry().intersects(tile._lock_badge.geometry()))

    def test_price_badge_is_preserved(self):
        tile = self.tile({"isFree": False, "priceExVatFormatted": "$5"})
        self.assertEqual(tile._access_label.text(), "Full Plan")
        self.assertEqual(tile._badge_text.text(), "$5")
        self.assertFalse(tile._badge_text.isHidden())

    def test_reflow_reserves_space_for_access_labels(self):
        container = self.ui._TileContainer()
        self.addCleanup(container.deleteLater)
        tiles = [self.ui.AssetTile(64, container) for _ in range(2)]
        for tile in tiles:
            tile.populate({"isFree": False})
        container.reflow(tiles, 1, 64)
        self.assertGreater(tiles[1].y(), tiles[0].geometry().bottom())
        self.assertGreater(container.height(), tiles[1].geometry().bottom())

    def test_detail_dialog_shows_same_access(self):
        from qtpy.QtWidgets import QFormLayout

        for asset, expected in (
            ({"isFree": True}, "Free"),
            ({"isFree": False, "canDownload": True}, "Full Plan"),
            ({"isPrivate": True, "isFree": True}, "Private"),
            ({}, "—"),
        ):
            with self.subTest(asset=asset):
                dialog = self.ui.AssetDetailDialog(asset)
                self.addCleanup(dialog.deleteLater)
                form = dialog.findChild(QFormLayout)
                for row in range(form.rowCount()):
                    label = form.itemAt(row, QFormLayout.LabelRole).widget()
                    if label.text() == "<b>Access</b>":
                        self.assertEqual(form.itemAt(row, QFormLayout.FieldRole).widget().text(), expected)
                        break
                else:
                    self.fail("Access row not found")
