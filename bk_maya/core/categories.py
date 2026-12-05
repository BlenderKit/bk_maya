"""Blendkit category tree for the asset bar's category filter.

The shared Client sends a ``categories_update`` task when an app subscribes;
until it arrives the copy bundled in ``data/categories.json`` is used.
Searches narrow to a category with ``category_subtree:<slug>``, as in Blender.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from typing import Any

from . import client_lib

log = logging.getLogger(__name__)

ASSET_TYPE_ROOTS = frozenset({"model", "material", "scene", "hdr", "brush", "printable"})
"""Top-level slugs: searching their whole subtree gives irrelevant results."""

_BUNDLED = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "categories.json")

_categories: list[dict[str, Any]] = []
_listeners: list[Callable[[], None]] = []


def _load_bundled() -> list[dict[str, Any]]:
    try:
        with open(_BUNDLED, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        log.debug("Bundled categories unavailable: %s", exc)
        return []
    return data if isinstance(data, list) else []


def categories() -> list[dict[str, Any]]:
    """Current category tree (from the Client, else the bundled copy)."""
    global _categories
    if not _categories:
        _categories = _load_bundled()
    return _categories


def asset_categories(tree: list[dict[str, Any]], asset_type: str) -> list[tuple[str, str]]:
    """``(label, slug)`` pairs below the top category of *asset_type*, two levels deep.

    Args:
        tree: Category tree as sent by the server.
        asset_type: Asset type whose top category is listed.

    Returns:
        Child categories, with grandchildren indented by four spaces.
    """
    root = next((c for c in tree or [] if isinstance(c, dict) and c.get("slug") == asset_type), None)
    pairs: list[tuple[str, str]] = []
    for child in (root or {}).get("children") or []:
        if not isinstance(child, dict) or not child.get("slug"):
            continue
        pairs.append((str(child.get("name") or child["slug"]), str(child["slug"])))
        pairs.extend(
            ("    " + str(grandchild.get("name") or grandchild["slug"]), str(grandchild["slug"]))
            for grandchild in child.get("children") or []
            if isinstance(grandchild, dict) and grandchild.get("slug")
        )
    return pairs


def search_slug(slug: str) -> str:
    """Slug to filter by, or ``""`` for none (whole asset types are not filtered)."""
    slug = str(slug or "").strip()
    return "" if slug in ASSET_TYPE_ROOTS else slug


def add_listener(cb: Callable[[], None]) -> None:
    if cb not in _listeners:
        _listeners.append(cb)


def remove_listener(cb: Callable[[], None]) -> None:
    if cb in _listeners:
        _listeners.remove(cb)


def _on_categories_task(task: dict[str, Any]) -> None:
    global _categories
    if task.get("status") != "finished":
        return
    result = task.get("result")
    if not isinstance(result, list) or not result:
        return
    _categories = result
    for cb in tuple(_listeners):
        try:
            cb()
        except Exception:
            log.exception("Categories listener raised")


client_lib.add_task_listener("categories_update", _on_categories_task)
