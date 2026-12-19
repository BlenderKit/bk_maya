"""Asset card, using real Qt widgets when a Qt binding is available."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from qtpy.QtWidgets import QApplication, QLabel, QPushButton

    from bk_maya.ui import asset_bar
except ImportError:
    asset_bar = None

ASSET = {
    "name": "Rope",
    "id": "v1",
    "assetBaseId": "a1",
    "assetType": "model",
    "isFree": True,
    "license": "cc_zero",
    "author": {"id": 4, "fullName": "Ann"},
    "ratingsAverage": {"quality": 9.2},
    "ratingsCount": {"quality": 1},
}


@unittest.skipIf(asset_bar is None, "Maya and a Qt binding are required")
class AssetCardTest(unittest.TestCase):
    def _card(self, asset, logged_in=True):
        self.app = QApplication.instance() or QApplication([])
        feedback = asset_bar.bk_feedback
        preload = patch.object(asset_bar, "preload")
        preload.start()
        self.addCleanup(preload.stop)
        for name in ("request_rating", "request_comments", "request_not_used_reasons"):
            patcher = patch.object(feedback, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        with patch.object(asset_bar.auth, "is_logged_in", return_value=logged_in):
            card = asset_bar.AssetDetailDialog(asset)
        self.addCleanup(card.reject)
        return card

    def _texts(self, card, kind):
        return [widget.text() for widget in card.findChildren(kind)]

    def test_facts_and_actions(self):
        card = self._card(ASSET)
        labels = self._texts(card, QLabel)
        self.assertIn("Model  ·  Free  ·  CC0", labels)
        self.assertIn("★ 9.2 / 10   (1 rating)", labels)
        buttons = self._texts(card, QPushButton)
        self.assertIn("by Ann", buttons)
        self.assertIn("Bookmark", buttons)
        card._show_collection_count(2)
        self.assertEqual(card._collect_btn.text(), "In 2 collections  ▾")
        self.assertFalse(any(button.autoDefault() for button in card.findChildren(QPushButton)))

    def test_logged_out_card_has_no_account_actions(self):
        buttons = self._texts(self._card({**ASSET, "ratingsAverage": None}, logged_in=False), QPushButton)
        self.assertEqual(buttons, ["by Ann", "View on Blendkit.com"])

    def test_extra_height_goes_to_the_comments(self):
        card = self._card(ASSET)
        comments = [{"userName": "Bob", "comment": "nice"}]
        with patch.dict(asset_bar.bk_feedback.comments, {"a1": comments}):
            card._on_feedback("comments", "a1")
        card.show()
        self.app.processEvents()
        button, view = card._collect_btn, card._comments_view
        top, height = button.y(), view.height()
        card.resize(card.width(), card.height() + 200)
        self.app.processEvents()
        self.assertEqual(button.y(), top)
        self.assertEqual(view.height(), height + 200)

    def test_comments_are_shown_as_text(self):
        card = self._card(ASSET)
        comments = [{"userName": "Bob", "submitDate": "2026-01-02T03:04", "comment": "<b>nice</b>"}]
        with patch.dict(asset_bar.bk_feedback.comments, {"a1": comments}):
            card._on_feedback("comments", "a1")
        self.assertIn("<b>nice</b>", card._comments_view.toPlainText())
        self.assertEqual(card._comments_title.text(), "Comments (1)")
