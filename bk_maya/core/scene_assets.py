"""Blendkit assets in the Maya scene: identity metadata and usage reports.

Imported asset groups and HDRI dome lights carry string attributes with the
asset's ids, resolution and search data, so the plugin can find them again
(swap an HDRI image, change resolution) and, when the scene is saved, report
the Blendkit assets it contains to the server in the Blender add-on's format
so creators are credited for use.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any

try:
    import maya.cmds as cmds  # type: ignore[import-not-found]
except ImportError:  # unit tests outside Maya
    cmds = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

ATTR_BASE_ID = "blendkitAssetBaseId"
ATTR_VERSION_ID = "blendkitAssetId"
ATTR_TYPE = "blendkitAssetType"
ATTR_RESOLUTION = "blendkitResolution"
ATTR_DATA = "blendkitAssetData"
ATTR_SOURCE = "blendkitSourceFile"

SCENE_UUID_KEY = "blendkitSceneUuid"
SAVE_REPORT_HEARTBEAT_SECONDS = 3600
"""An unchanged scene is reported at most once per this many seconds."""

_last_reports: dict[tuple[str, str], tuple[float, dict[str, int]]] = {}
_save_callback_id: Any = None


# ── Metadata ─────────────────────────────────────────────────────────────────


def asset_attributes(asset: dict[str, Any], resolution: str, source_file: str = "") -> dict[str, str]:
    """String attributes stored on an imported node for *asset*."""
    return {
        ATTR_BASE_ID: str(asset.get("assetBaseId") or ""),
        ATTR_VERSION_ID: str(asset.get("id") or ""),
        ATTR_TYPE: str(asset.get("assetType") or ""),
        ATTR_RESOLUTION: str(resolution or ""),
        ATTR_DATA: json.dumps(asset, separators=(",", ":"), default=str),
        ATTR_SOURCE: str(source_file or ""),
    }


def tag_node(node: str, asset: dict[str, Any], resolution: str, source_file: str = "") -> None:
    """Store the asset's identity on *node* (adds string attributes as needed)."""
    if cmds is None or not node or not cmds.objExists(node):
        return
    for name, value in asset_attributes(asset, resolution, source_file).items():
        try:
            if not cmds.attributeQuery(name, node=node, exists=True):
                cmds.addAttr(node, longName=name, dataType="string")
            cmds.setAttr(f"{node}.{name}", value, type="string")
        except Exception as exc:
            log.debug("Could not set %s on %s: %s", name, node, exc)


def read_attr(node: str, name: str) -> str:
    if cmds is None:
        return ""
    try:
        if cmds.attributeQuery(name, node=node, exists=True):
            return str(cmds.getAttr(f"{node}.{name}") or "")
    except Exception:
        pass
    return ""


def asset_from_node(node: str) -> dict[str, Any]:
    """Search data stored on *node*, or ``{}``."""
    try:
        data = json.loads(read_attr(node, ATTR_DATA) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def blendkit_nodes() -> list[str]:
    """Every node in the scene carrying a Blendkit asset id."""
    if cmds is None:
        return []
    try:
        return cmds.ls(f"*.{ATTR_BASE_ID}", objectsOnly=True, recursive=True, long=True) or []
    except Exception:
        return []


def find_hdri_dome() -> str:
    """The Blendkit HDRI dome light already in the scene, or ``""``."""
    for node in blendkit_nodes():
        if read_attr(node, ATTR_TYPE) in ("hdr", "hdri"):
            return node
    return ""


def tagged_ancestor(node: str) -> str:
    """*node* or its nearest DAG ancestor carrying Blendkit metadata, or ``""``."""
    if cmds is None or not node:
        return ""
    current = node
    while current:
        if read_attr(current, ATTR_BASE_ID):
            return current
        parents = cmds.listRelatives(current, parent=True, fullPath=True) or []
        current = parents[0] if parents else ""
    return ""


def selected_asset_node() -> str:
    """The Blendkit asset node of the first selected object, or ``""``."""
    if cmds is None:
        return ""
    for node in cmds.ls(selection=True, long=True) or []:
        found = tagged_ancestor(node)
        if found:
            return found
    return ""


# ── Usage reports ────────────────────────────────────────────────────────────


def _visible(node: str) -> bool:
    try:
        return bool(cmds.getAttr(f"{node}.visibility"))
    except Exception:
        return True


def collect_present_assets() -> dict[str, int]:
    """``{assetBaseId: count}`` of visible Blendkit assets in the scene."""
    counts: dict[str, int] = {}
    for node in blendkit_nodes():
        base_id = read_attr(node, ATTR_BASE_ID)
        if base_id and _visible(node):
            counts[base_id] = counts.get(base_id, 0) + 1
    return counts


def scene_uuid(*, create: bool = True) -> str:
    """Persistent id of the open scene (stored in ``fileInfo``)."""
    if cmds is None:
        return ""
    try:
        values = cmds.fileInfo(SCENE_UUID_KEY, query=True) or []
    except Exception:
        values = []
    value = values[0] if values else ""
    if not value and create:
        value = str(uuid.uuid4())
        cmds.fileInfo(SCENE_UUID_KEY, value)
    return value


def build_report(scene_id: str, event: str, counts: dict[str, int], now: float | None = None) -> dict[str, Any] | None:
    """Usage report in the Blender add-on's format, or ``None`` when not due.

    A scene whose asset counts did not change is reported again only after
    :data:`SAVE_REPORT_HEARTBEAT_SECONDS`.

    Args:
        scene_id: Persistent scene id.
        event: Report event, e.g. ``save``.
        counts: ``{assetBaseId: usage count}``.
        now: Monotonic time, for tests.

    Returns:
        The report dict, or ``None``.
    """
    if not scene_id:
        return None
    now = time.monotonic() if now is None else now
    last = _last_reports.get((event, scene_id))
    if last is not None and last[1] == counts and now - last[0] < SAVE_REPORT_HEARTBEAT_SECONDS:
        return None
    _last_reports[(event, scene_id)] = (now, dict(counts))
    return {
        "scene": scene_id,
        "event": event,
        "assetusageSet": [
            {"asset": asset_id, "usageCount": count, "proximitySet": []} for asset_id, count in sorted(counts.items())
        ],
    }


def report_usage(event: str = "save") -> bool:
    """Send a usage report for the open scene if due; ``True`` when one was sent."""
    from . import auth, client_lib
    from .prefs import prefs

    if not getattr(prefs, "send_usage_data", True):
        return False
    try:
        counts = collect_present_assets()
        report = build_report(scene_uuid(create=bool(counts)), event, counts)
        if report is None:
            return False
        client_lib.ensure_running()
        client_lib.report_usages(report, auth.get_api_key())
        return True
    except Exception as exc:
        log.warning("Blendkit usage report failed: %s", exc)
        return False


def _after_save(*_args: Any) -> None:
    report_usage("save")


def register_callbacks() -> None:
    """Report usage after every scene save (call from ``initializePlugin``)."""
    global _save_callback_id
    if _save_callback_id is not None:
        return
    try:
        import maya.api.OpenMaya as om2  # type: ignore[import-not-found]

        _save_callback_id = om2.MSceneMessage.addCallback(om2.MSceneMessage.kAfterSave, _after_save)
    except Exception as exc:
        log.warning("Could not register the Blendkit scene-save callback: %s", exc)


def unregister_callbacks() -> None:
    global _save_callback_id
    if _save_callback_id is None:
        return
    try:
        import maya.api.OpenMaya as om2  # type: ignore[import-not-found]

        om2.MMessage.removeCallback(_save_callback_id)
    except Exception as exc:
        log.debug("Could not remove the scene-save callback: %s", exc)
    _save_callback_id = None
