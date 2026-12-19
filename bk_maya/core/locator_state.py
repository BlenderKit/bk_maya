"""Shared mutable state for the placement locator.

Maya loads ``bk_maya/plugins/placement_locator.py`` via ``cmds.loadPlugin``,
which executes the file as a *plug-in* with its own private module instance.
The rest of the addon imports the same file via the regular Python import
system (``from bk_maya.plugins import placement_locator``).  Those two paths
produce two different module objects with independent globals — so a dict
defined at module level inside ``placement_locator.py`` is unreachable from
the addon side.

This module exists solely to give both sides a single, shared object to
read from and write into.
"""

from __future__ import annotations

# Per-locator proxor wire-frame snapshots (list of polylines).
proxor_registry: dict[str, list] = {}

# Per-locator proxor mesh snapshots (flat list of triangle vertices,
# local-space, already axis-swapped to Maya Y-up and scaled to
# internal units). 3 consecutive verts = 1 triangle.
proxor_mesh_registry: dict[str, list] = {}

# Per-locator arrows on the floor, showing where the front of the proxor is
# (two line segments, in the same space as the proxor).
proxor_arrow_registry: dict[str, list] = {}

# Per-locator labels ({"name": str, "status": str}).
label_registry: dict[str, dict[str, str]] = {}

# Per-locator cancel callbacks. The download controller registers a
# zero-arg callable here so the viewport [X] badge (drawn by the locator's
# draw override) can be wired to an abort. The draw override only shows the
# badge when a callback is present for its node.
cancel_registry: dict[str, object] = {}


def set_cancel_callback(node_name: str, cb) -> None:
    if not node_name:
        return
    cancel_registry[node_name] = cb


def clear_cancel_callback(node_name: str) -> None:
    cancel_registry.pop(node_name, None)


def get_cancel_callback(node_name: str):
    return cancel_registry.get(node_name)


def has_cancel_callback(node_name: str) -> bool:
    return node_name in cancel_registry


# Screen-space offset (logical px, before Maya UI scaling) of the [X] cancel
# badge from the projected asset-name anchor: centred just above the name.
# Kept in screen space so the badge stays glued to the label regardless of
# camera angle, zoom or asset size (a world-space offset drifted wildly).
BADGE_OFFSET_PX = (0.0, 18.0)


def gizmo_anchors(loc, bbox_min, bbox_max):
    """Return world-space anchors for the gizmo's floating name + status text.

    Shared by the draw override (to place the text and the [X] badge) and the
    download controller's click handler (to hit-test the badge), so both agree
    on where the cancel button lives. The badge itself sits at
    :func:`badge_pixel_offset` from the projected name anchor.

    Returns ``(name_anchor, status_anchor)`` as ``(x, y, z)`` tuples in world
    space.
    """
    cx, cy, cz = loc
    height = max(1e-3, bbox_max[1] - bbox_min[1])
    top_y = bbox_max[1] + max(2.0, 0.05 * height)
    name_anchor = (cx, cy + top_y, cz)
    status_anchor = (cx, cy + top_y - max(1.5, 0.03 * height), cz)
    return name_anchor, status_anchor


def badge_pixel_offset() -> tuple[float, float]:
    """Return the [X] badge offset from the name anchor in viewport pixels.

    Viewport pixels have a bottom-left origin (``M3dView.worldToView`` and
    ``MUIDrawManager.text2d``), so a positive y moves the badge up. Scaled by
    Maya's UI scale so it tracks the text size on HiDPI displays.
    """
    dx, dy = BADGE_OFFSET_PX
    try:
        import maya.api.OpenMayaUI as omui2

        scale = float(omui2.MQtUtil.dpiScale(1.0))
    except Exception:
        scale = 1.0
    return dx * scale, dy * scale


def set_label(node_name: str, *, name: str | None = None, status: str | None = None) -> None:
    if not node_name:
        return
    entry = label_registry.setdefault(node_name, {"name": "", "status": ""})
    if name is not None:
        entry["name"] = str(name)
    if status is not None:
        entry["status"] = str(status)


def clear_label(node_name: str) -> None:
    label_registry.pop(node_name, None)


def get_label(node_name: str) -> dict[str, str]:
    return label_registry.get(node_name) or {"name": "", "status": ""}


def set_proxor_lines(node_name: str, lines: list) -> None:
    if not node_name:
        return
    proxor_registry[node_name] = lines
    _update_proxor_arrow(node_name)


def clear_proxor_lines(node_name: str) -> None:
    proxor_registry.pop(node_name, None)
    _update_proxor_arrow(node_name)


def get_proxor_lines(node_name: str) -> list:
    return proxor_registry.get(node_name) or []


def set_proxor_mesh(node_name: str, verts: list) -> None:
    if not node_name:
        return
    proxor_mesh_registry[node_name] = verts
    _update_proxor_arrow(node_name)


def clear_proxor_mesh(node_name: str) -> None:
    proxor_mesh_registry.pop(node_name, None)
    _update_proxor_arrow(node_name)


def get_proxor_mesh(node_name: str) -> list:
    return proxor_mesh_registry.get(node_name) or []


def _update_proxor_arrow(node_name: str) -> None:
    """Fit the arrow to the proxor: from its front bottom corners to a tip.

    Same shape as ``bk_proxor``'s ``prx_to_arrow_segments``. The front is +Z.
    """
    points = get_proxor_mesh(node_name) or [p for line in get_proxor_lines(node_name) for p in line]
    if not points:
        proxor_arrow_registry.pop(node_name, None)
        return
    left = min(p[0] for p in points)
    right = max(p[0] for p in points)
    floor = min(p[1] for p in points)
    front = max(p[2] for p in points)
    tip = ((left + right) / 2, floor, front + (right - left) / 2)
    proxor_arrow_registry[node_name] = [((left, floor, front), tip), ((right, floor, front), tip)]


def get_proxor_arrow(node_name: str) -> list:
    return proxor_arrow_registry.get(node_name) or []
