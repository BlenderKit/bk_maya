"""Thumbnail padlock regressions using Maya's Qt runtime."""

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

    def test_padlock_matches_blender_download_permission(self):
        cases = (
            ({"isFree": False, "canDownload": False}, True),
            ({"isFree": False, "canDownload": 0}, True),
            ({"isFree": False, "canDownload": True}, False),
            ({"isFree": True, "canDownload": True}, False),
            ({"isFree": True, "canDownload": False}, True),
            ({}, False),
            ({"canDownload": None}, False),
        )
        for asset, locked in cases:
            with self.subTest(asset=asset):
                tile = self.tile(asset)
                self.assertEqual(not tile._lock_badge.isHidden(), locked)
                if locked:
                    self.assertFalse(tile._lock_badge.pixmap().isNull())
                labels = [label.text() for label in tile.findChildren(self.ui.QLabel)]
                self.assertNotIn("Free", labels)
                self.assertNotIn("Full Plan", labels)
                self.assertNotIn("Private", labels)

    def test_padlock_stays_in_thumbnail_corner_after_resize(self):
        tile = self.tile({"isFree": False, "canDownload": False})
        for width in (128, 64):
            tile.resize_to(width)
            self.assertEqual(tile._lock_badge.x(), tile._thumb.width() - self.ui._BADGE_SIZE - 4)
            self.assertEqual(tile._lock_badge.y(), tile._thumb.height() - self.ui._BADGE_SIZE - 4)
            self.assertTrue(tile._thumb.rect().contains(tile._lock_badge.geometry()))

    def test_tile_keeps_original_compact_layout(self):
        tile = self.tile({"isFree": False, "canDownload": True})
        tile.show()
        self.app.processEvents()
        layout = tile.layout()
        self.assertEqual(layout.count(), 2)
        self.assertIs(layout.itemAt(0).widget(), tile._thumb)
        self.assertIs(layout.itemAt(1).widget(), tile._name)

    def test_price_badge_is_preserved(self):
        tile = self.tile({"isFree": False, "priceExVatFormatted": "$5"})
        self.assertEqual(tile._badge_text.text(), "$5")
        self.assertFalse(tile._badge_text.isHidden())

    def test_click_places_at_origin_once_even_on_double_click(self):
        from qtpy.QtCore import QEvent, QPointF, Qt
        from qtpy.QtGui import QMouseEvent
        from qtpy.QtWidgets import QApplication

        from bk_maya.ui import placement

        tile = self.tile({"assetType": "model", "name": "Car"})
        tile.show()
        self.app.processEvents()
        point = QPointF(10, 10)
        glob = QPointF(tile.mapToGlobal(point.toPoint()))

        def send(kind):
            held = Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton
            event = QMouseEvent(kind, point, glob, Qt.LeftButton, held, Qt.NoModifier)
            QApplication.sendEvent(tile, event)

        with patch.object(placement, "place_at_origin") as place:
            send(QEvent.MouseButtonPress)
            send(QEvent.MouseButtonRelease)
            self.assertEqual(place.call_count, 1)
            send(QEvent.MouseButtonDblClick)
            send(QEvent.MouseButtonRelease)
            self.assertEqual(place.call_count, 1)

    def test_locked_actions_show_notice_without_placement_or_download(self):
        from qtpy.QtWidgets import QMessageBox

        from bk_maya.core import download
        from bk_maya.ui import placement

        for asset_type in ("model", "material", "hdr"):
            asset = {"assetType": asset_type, "isFree": False, "canDownload": False}
            for action, args in (
                (placement.start_drag, (asset, "")),
                (placement.place_at_origin, (asset, "")),
                (download.download_asset, (asset,)),
            ):
                with (
                    self.subTest(asset_type=asset_type, action=action),
                    patch.object(QMessageBox, "information") as notice,
                    patch.object(placement.DragSession, "get") as session,
                    patch.object(placement, "_is_material_asset") as material_check,
                    patch.object(download, "_DownloadController") as controller,
                ):
                    action(*args)
                    notice.assert_called_once()
                    self.assertIn("Full Plan", notice.call_args.args[2])
                    session.assert_not_called()
                    material_check.assert_not_called()
                    controller.assert_not_called()

    def test_downloadable_full_plan_asset_is_not_blocked(self):
        from qtpy.QtWidgets import QMessageBox

        from bk_maya.core import download
        from bk_maya.ui import placement

        asset = {"isFree": False, "canDownload": True}
        with (
            patch.object(QMessageBox, "information") as notice,
            patch.object(placement.DragSession, "get") as session,
            patch.object(download, "_DownloadController") as controller,
            patch.object(download, "_active_jobs", []),
        ):
            placement.start_drag(asset, "")
            session.return_value.start.assert_called_once_with(asset, "", delay_locator=True)
            download.download_asset(asset)
            controller.return_value.start.assert_called_once_with()
            notice.assert_not_called()

    def test_access_notice_does_not_mislabel_private_or_for_sale_assets(self):
        from qtpy.QtWidgets import QMessageBox

        from bk_maya.core import download

        for flags, expected in (
            ({"isPrivate": True}, "private"),
            ({"isForSale": True}, "purchased"),
            ({}, "not available"),
        ):
            with self.subTest(flags=flags), patch.object(QMessageBox, "information") as notice:
                self.assertFalse(download.ensure_download_access({"canDownload": False, **flags}))
                self.assertIn(expected, notice.call_args.args[2])
