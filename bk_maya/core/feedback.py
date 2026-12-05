"""Ratings, "I didn't use this" feedback and comments through the shared Client.

Requests go to the Client; results arrive on ``/report`` and are kept here,
keyed by asset version id (ratings) or assetBaseId (comments), with listeners
notified on Maya's GUI thread (where the report poller runs).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from . import auth, client_lib

log = logging.getLogger(__name__)

RATING_TYPES = ("quality", "working_hours", "bookmarks")
WORKING_HOURS_CHOICES = (0.5, 1, 2, 3, 4, 5, 6, 8, 10, 15, 20, 30, 50, 100, 150, 200, 250)
"""Complexity ("working hours") values offered for models, as in Blender."""

ratings: dict[str, dict[str, float]] = {}
comments: dict[str, list[dict[str, Any]]] = {}
not_used_reasons: list[dict[str, Any]] = []

Listener = Callable[[str, str], None]
"""``(kind, key)`` — kind is ``rating``, ``comments``, ``reasons`` or ``message``."""
_listeners: list[Listener] = []


def add_listener(cb: Listener) -> None:
    if cb not in _listeners:
        _listeners.append(cb)


def remove_listener(cb: Listener) -> None:
    if cb in _listeners:
        _listeners.remove(cb)


def _notify(kind: str, key: str) -> None:
    for cb in tuple(_listeners):
        try:
            cb(kind, key)
        except Exception:
            log.exception("Feedback listener raised")


def _require_login(action: str) -> str:
    api_key = auth.get_api_key()
    if not api_key:
        raise RuntimeError(f"Log in to Blendkit to {action}.")
    return api_key


# ── Requests ─────────────────────────────────────────────────────────────────


def request_rating(asset_id: str) -> None:
    """Load the user's own ratings of an asset version."""
    api_key = auth.get_api_key()
    if api_key and asset_id:
        client_lib.get_rating(str(asset_id), api_key)


def send_rating(asset_id: str, rating_type: str, value: float) -> None:
    """Rate an asset version.

    Args:
        asset_id: Asset version id.
        rating_type: ``quality`` (1-10), ``working_hours`` or ``bookmarks``.
        value: Rating value.

    Raises:
        ValueError: For an unknown rating type.
    """
    if rating_type not in RATING_TYPES:
        raise ValueError(f"Unknown rating type: {rating_type}")
    api_key = _require_login("rate assets")
    asset_id = str(asset_id)
    ratings.setdefault(asset_id, {})[rating_type] = float(value)
    client_lib.send_rating(asset_id, rating_type, float(value), api_key)
    _notify("rating", asset_id)


def request_not_used_reasons() -> None:
    if not not_used_reasons and auth.get_api_key():
        client_lib.get_not_used_reasons(auth.get_api_key())


def send_didnt_use(asset_id: str, reason_id: int | None = None) -> None:
    """Tell Blendkit the user downloaded an asset version but did not use it."""
    api_key = _require_login("send feedback")
    client_lib.send_didnt_use(str(asset_id), reason_id, api_key=api_key)


def request_comments(asset_base_id: str) -> None:
    if asset_base_id:
        client_lib.get_comments(str(asset_base_id), auth.get_api_key())


def post_comment(asset_base_id: str, text: str, reply_to_id: int = 0) -> None:
    """Post a comment on an asset.

    Args:
        asset_base_id: The asset's assetBaseId.
        text: Comment text.
        reply_to_id: Id of the comment replied to, or 0.

    Raises:
        ValueError: When *text* is empty.
    """
    text = str(text or "").strip()
    if not text:
        raise ValueError("Write a comment first.")
    api_key = _require_login("comment")
    client_lib.create_comment(str(asset_base_id), text, reply_to_id, api_key)


# ── Report tasks ─────────────────────────────────────────────────────────────


def _task_data(task: dict[str, Any]) -> dict[str, Any]:
    data = task.get("data")
    return data if isinstance(data, dict) else {}


def parse_ratings(result: Any) -> dict[str, float]:
    """``{rating_type: score}`` from a ``ratings/get_rating`` result."""
    parsed: dict[str, float] = {}
    rows = result.get("results") if isinstance(result, dict) else None
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        kind, score = row.get("ratingType"), row.get("score")
        if kind in RATING_TYPES and isinstance(score, (int, float)):
            parsed[kind] = float(score)
    return parsed


def handle_task(task: dict[str, Any]) -> None:
    """Store a feedback task's result and notify listeners."""
    ttype, status = task.get("task_type", ""), task.get("status", "")
    data, result = _task_data(task), task.get("result")
    if status == "error":
        if ttype in ("ratings/send_rating", "ratings/send_didnt_use", "comments/create_comment"):
            _notify("message", str(task.get("message") or "Request failed."))
        else:
            log.info("Blendkit %s failed: %s", ttype, task.get("message"))
        return
    if status != "finished":
        return
    if ttype == "ratings/get_rating":
        asset_id = str(data.get("asset_id") or "")
        ratings[asset_id] = parse_ratings(result)
        _notify("rating", asset_id)
    elif ttype == "ratings/get_not_used_reasons":
        rows = result.get("results") if isinstance(result, dict) else result
        not_used_reasons[:] = [r for r in rows or [] if isinstance(r, dict) and "id" in r]
        _notify("reasons", "")
    elif ttype == "ratings/send_didnt_use":
        _notify("message", "Thank you for the feedback.")
    elif ttype == "comments/get_comments":
        asset_id = str(data.get("asset_id") or "")
        rows = result.get("results") if isinstance(result, dict) else []
        comments[asset_id] = [c for c in rows or [] if isinstance(c, dict)]
        _notify("comments", asset_id)
    elif ttype == "comments/create_comment":
        _notify("message", "Comment posted.")
        request_comments(str(data.get("asset_id") or ""))


for _task_type in (
    "ratings/get_rating",
    "ratings/send_rating",
    "ratings/get_not_used_reasons",
    "ratings/send_didnt_use",
    "comments/get_comments",
    "comments/create_comment",
):
    client_lib.add_task_listener(_task_type, handle_task)


def clear() -> None:
    """Forget cached ratings and comments (logout)."""
    ratings.clear()
    comments.clear()
