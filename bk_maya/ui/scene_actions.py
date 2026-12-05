"""Menu actions on Blendkit assets already in the Maya scene."""

from __future__ import annotations

import logging

from qtpy.QtWidgets import QApplication, QInputDialog, QMessageBox

from ..core import download, scene_assets

log = logging.getLogger(__name__)

RESOLUTIONS = ("512", "1024", "2048", "4096", "8192", "ORIGINAL")


def change_selected_resolution() -> None:
    """Ask for a texture resolution and swap it into the selected Blendkit asset."""
    parent = QApplication.activeWindow()
    node = scene_assets.selected_asset_node()
    if not node:
        QMessageBox.information(parent, "Blendkit", "Select an asset imported from Blendkit first.")
        return
    current = scene_assets.read_attr(node, scene_assets.ATTR_RESOLUTION)
    index = RESOLUTIONS.index(current) if current in RESOLUTIONS else len(RESOLUTIONS) - 1
    choice, ok = QInputDialog.getItem(
        parent,
        "Blendkit — Change Resolution",
        f"Texture resolution for {node.rsplit('|', 1)[-1]}:",
        list(RESOLUTIONS),
        index,
        False,
    )
    if not ok or choice == current:
        return
    if not download.change_resolution(node, choice):
        QMessageBox.warning(parent, "Blendkit", "The selected node has no stored Blendkit asset data.")
