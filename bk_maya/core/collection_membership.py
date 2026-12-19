"""Adding assets to the user's own collections, and removing them.

Qt-free and blocking; the UI calls it on one worker thread, so changes reach
the server in the order they were made.

Server API (``/api/v1/collections/``), as the Blender add-on uses it:

- ``?scope=mine`` lists the user's collections.
- ``containing/<asset uuid>/`` lists the visible collections with the asset.
- ``<uuid>/membership/`` reads (GET) or replaces (PUT) all assets of a
  collection. PUT needs the revision that was read, and is refused with 409
  when the collection changed since, so every change reads it first.
- POST creates a collection, private by default.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ..api import client as api
from . import asset_collections

PAGE_SIZE = 100  # the most the server allows
MAX_CONFLICTS = 3  # how often a change is retried when the collection changed

# What load() returned for each asset, with the time, so that a list prepared in
# advance opens at once. Dropped when the key changes (another user, new token).
FRESH_SECONDS = 10
_lock = threading.Lock()
_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_cache_key = ""
_listings = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bk_collections")


class CollectionError(Exception):
    """A request failed; the text can be shown to the user."""


def _send(method: str, path: str, api_key: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Send a JSON request to the collections API and return its JSON body."""
    headers = {**api._DEFAULT_HEADERS, "Authorization": f"Bearer {api_key}"}
    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode()
    request = urllib.request.Request(asset_collections.collections_url(path), data=body, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=15) as response:  # nosec B310
        text = response.read().decode("utf-8")
    return json.loads(text) if text.strip() else {}


def _error_text(exc: Exception) -> str:
    """Return the server's explanation of a failed request, else the error itself."""
    if isinstance(exc, urllib.error.HTTPError):
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail")
        except (OSError, ValueError, AttributeError):
            detail = None
        while isinstance(detail, (dict, list)) and detail:
            detail = next(iter(detail.values())) if isinstance(detail, dict) else detail[0]
        if detail:
            return str(detail)
    return str(exc)


def _all_pages(path: str, api_key: str) -> list[dict[str, Any]]:
    """Return the collections of all pages of a listing."""
    results: list[dict[str, Any]] = []
    query = f"?page_size={PAGE_SIZE}"
    if "?" in path:
        path, _, rest = path.partition("?")
        query += f"&{rest}"
    while query:
        page = _send("GET", path + query, api_key)
        results.extend(c for c in page.get("results") or [] if c.get("uuid"))
        # Only the query is kept, so a proxy cannot redirect requests.
        next_query = urllib.parse.urlparse(page.get("next") or "").query
        query = f"?{next_query}" if next_query else ""
    return results


def _entry(collection: dict[str, Any], contains: bool) -> dict[str, Any]:
    return {
        "id": str(collection["uuid"]),
        "title": collection.get("title") or "Untitled collection",
        "count": int(collection.get("itemCount") or 0),
        "contains": contains,
    }


def _remembered(asset_uuid: str, api_key: str, max_age: float) -> list[dict[str, Any]] | None:
    """Return a copy of what load() returned at most *max_age* seconds ago."""
    with _lock:
        if api_key != _cache_key or asset_uuid not in _cache:
            return None
        loaded_at, entries = _cache[asset_uuid]
        if time.monotonic() - loaded_at > max_age:
            return None
        return [dict(entry) for entry in entries]


def cached(asset_uuid: str, api_key: str) -> list[dict[str, Any]] | None:
    """Return the last loaded collections of the user without waiting.

    Args:
        asset_uuid: ``assetBaseId`` of the asset.
        api_key: The logged-in user's key.

    Returns:
        What :func:`load` returned last, or None when it has to be loaded.
    """
    return _remembered(asset_uuid, api_key, float("inf"))


def clear_cache() -> None:
    """Forget the loaded collections."""
    with _lock:
        _cache.clear()


def _remember_change(collection_id: str, asset_uuid: str, contains: bool, count: int) -> None:
    with _lock:
        for uuid, (_loaded_at, entries) in _cache.items():
            for entry in entries:
                if entry["id"] == collection_id:
                    entry["count"] = count
                    if uuid == asset_uuid:
                        entry["contains"] = contains


def load(asset_uuid: str, api_key: str) -> list[dict[str, Any]]:
    """Return the user's collections, sorted by title.

    A result younger than ``FRESH_SECONDS`` is used again.

    Args:
        asset_uuid: ``assetBaseId`` of the asset.
        api_key: The logged-in user's key.

    Returns:
        Dicts with ``id``, ``title``, ``count`` (of assets) and ``contains``,
        which tells whether the asset is in the collection.

    Raises:
        CollectionError: When the collections cannot be loaded.
    """
    global _cache_key
    fresh = _remembered(asset_uuid, api_key, FRESH_SECONDS)
    if fresh is not None:
        return fresh
    # Both at once; one after the other took twice as long.
    listings = [_listings.submit(_all_pages, path, api_key) for path in ("?scope=mine", f"containing/{asset_uuid}/")]
    try:
        mine, containing = (listing.result() for listing in listings)
    except (OSError, ValueError) as exc:
        raise CollectionError(f"Could not load your collections: {_error_text(exc)}") from exc
    inside = {str(collection["uuid"]) for collection in containing}
    entries = [_entry(collection, str(collection["uuid"]) in inside) for collection in mine]
    entries.sort(key=lambda entry: (entry["title"].casefold(), entry["id"]))
    with _lock:
        if api_key != _cache_key:
            _cache.clear()
            _cache_key = api_key
        _cache[asset_uuid] = (time.monotonic(), [dict(entry) for entry in entries])
    return entries


def set_in_collection(collection_id: str, asset_uuid: str, wanted: bool, api_key: str) -> int:
    """Add the asset to a collection of the user, or remove it.

    Args:
        collection_id: Collection uuid.
        asset_uuid: ``assetBaseId`` of the asset.
        wanted: True to add the asset, False to remove it.
        api_key: The logged-in user's key.

    Returns:
        How many assets the collection has now.

    Raises:
        CollectionError: When the change is refused.
    """
    path = f"{collection_id}/membership/"
    conflicts = 0
    while True:
        try:
            current = _send("GET", path, api_key)
            assets = [str(asset) for asset in current.get("assetUuids") or []]
            if (asset_uuid in assets) == wanted:
                _remember_change(collection_id, asset_uuid, wanted, len(assets))
                return len(assets)
            changed = [*assets, asset_uuid] if wanted else [a for a in assets if a != asset_uuid]
            _send("PUT", path, api_key, {"revision": current.get("revision"), "asset_uuids": changed})
            _remember_change(collection_id, asset_uuid, wanted, len(changed))
            return len(changed)
        except (OSError, ValueError) as exc:
            if getattr(exc, "code", 0) == 409 and conflicts < MAX_CONFLICTS:
                conflicts += 1
                continue
            clear_cache()  # show what is really saved
            raise CollectionError(f"Could not change the collection: {_error_text(exc)}") from exc


def create(title: str, asset_uuid: str, api_key: str) -> None:
    """Create a private collection with the asset in it.

    Args:
        title: Title of the collection.
        asset_uuid: ``assetBaseId`` of the asset.
        api_key: The logged-in user's key.

    Raises:
        CollectionError: When the server refuses.
    """
    clear_cache()
    try:
        collection = _send("POST", "", api_key, {"title": title})
    except (OSError, ValueError) as exc:
        raise CollectionError(f"Could not create the collection: {_error_text(exc)}") from exc
    set_in_collection(str(collection.get("uuid")), asset_uuid, True, api_key)
