"""Asset collections: lists of assets curated by their owner on blendkit.com.

Qt-free helpers for the Collections tab of the asset bar. All network calls
are blocking; the UI runs them on a worker thread.

Server API (``/api/v1/collections/``), as the Blender add-on uses it:

- ``?scope=all|mine|bookmarked&search=&ordering=`` lists collections.
- ``<uuid>/preview/`` returns the first assets, used for the tile cover.
- ``<uuid>/bookmark/`` adds (PUT) or removes (DELETE) a bookmark.
- A search with ``collection:<uuid>`` returns the collection's assets with the
  full asset data that download and drag and drop need.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from typing import Any

from ..api import client as api
from . import global_vars

ASSET_TYPE = "collection"
SCOPES = ("all", "mine", "bookmarked")
LIST_PAGE_SIZE = 50
ORDERING = "-modified"


def collections_url(path: str = "") -> str:
    """Return the URL of a collections API endpoint.

    Args:
        path: Path and query under ``/collections/``.

    Returns:
        The absolute URL on the current server.
    """
    return f"{global_vars.SERVER}/api/v1/collections/{path}"


def list_url(scope: str = "all", search: str = "", page_size: int = LIST_PAGE_SIZE) -> str:
    """Return the URL listing collections.

    Args:
        scope: One of ``SCOPES``.
        search: Words matched against collection titles and descriptions.
        page_size: Collections per page.

    Returns:
        The listing URL.

    Raises:
        ValueError: For an unknown scope.
    """
    if scope not in SCOPES:
        raise ValueError(f"Unknown collections scope: {scope}")
    params: dict[str, Any] = {"scope": scope, "page_size": page_size, "ordering": ORDERING}
    if search.strip():
        params["search"] = search.strip()
    return collections_url("?" + urllib.parse.urlencode(params))


def page_url(next_url: str) -> str:
    """Return a ``next`` page link on the current server.

    Args:
        next_url: The ``next`` link of a listing response.

    Returns:
        The same query on the configured server, so a proxy or a server
        that reports another host cannot redirect requests.
    """
    query = urllib.parse.urlparse(next_url).query
    return collections_url(f"?{query}" if query else "")


def parse_collection(data: dict[str, Any]) -> dict[str, Any]:
    """Return the tile data of a collection from the collections API.

    Args:
        data: A collection as the listing returns it.

    Returns:
        A dict with ``assetType`` "collection" and the fields tiles show.
    """
    uuid = str(data.get("uuid", ""))
    title = data.get("title") or "Untitled collection"
    return {
        "assetType": ASSET_TYPE,
        "id": uuid,
        "assetBaseId": uuid,
        "name": title,
        "description": data.get("description") or "",
        "ownerId": str(data.get("ownerId", "")),
        "ownerName": data.get("ownerName") or "",
        "itemCount": int(data.get("itemCount") or 0),
        "visibility": data.get("visibility") or "",
        "price": data.get("price"),
        "owned": bool(data.get("owned", False)),
        "canEdit": bool(data.get("canEdit", False)),
    }


def parse_listing(data: dict[str, Any]) -> tuple[list[dict[str, Any]], int, str]:
    """Split a listing response.

    Args:
        data: JSON body of a listing request.

    Returns:
        ``(collections, total count, next page link)``.
    """
    results = [parse_collection(c) for c in data.get("results") or [] if c.get("uuid")]
    return results, int(data.get("count") or len(results)), data.get("next") or ""


def tooltip(collection: dict[str, Any]) -> str:
    """Return the tooltip of a collection tile."""
    count = collection.get("itemCount", 0)
    lines = [collection.get("name", ""), f"{count} asset{'s' if count != 1 else ''}"]
    if collection.get("ownerName"):
        lines.append(f"by {collection['ownerName']}")
    if collection.get("description"):
        lines.append(collection["description"])
    return "\n".join(line for line in lines if line)


def price_label(collection: dict[str, Any]) -> str:
    """Return the price badge text of a paid collection, '' when free or owned."""
    try:
        price = float(collection.get("price") or 0)
    except (TypeError, ValueError):
        return ""
    if price <= 0 or collection.get("owned") or collection.get("canEdit"):
        return ""
    return f"${price:.0f}" if price.is_integer() else f"${price:.2f}"


def cover_url(preview: dict[str, Any], asset_types: tuple[str, ...] | list[str] = ()) -> str:
    """Return the thumbnail URL to use as a collection's cover.

    Args:
        preview: JSON body of ``<uuid>/preview/``.
        asset_types: Preferred asset types; the first asset of one of them
            wins, else the first asset with a thumbnail.

    Returns:
        The thumbnail URL, or '' when no asset has one.
    """
    assets = [a for a in preview.get("assets") or [] if a.get("thumbnailUrl")]
    for asset in assets:
        if asset.get("assetType") in asset_types:
            return asset["thumbnailUrl"]
    return assets[0]["thumbnailUrl"] if assets else ""


def page_on_website(uuid: str) -> str:
    """Return the website page of a collection."""
    return f"{global_vars.SERVER}/collections/{uuid}/"


def search_filters(uuid: str) -> dict[str, str]:
    """Return the search filters that limit a search to a collection's assets."""
    return {"collection": uuid}


# ── Network (blocking; call from a worker thread) ────────────────────────────


def fetch_listing(url: str, api_key: str = "") -> tuple[list[dict[str, Any]], int, str]:
    """GET a listing page.

    Args:
        url: From ``list_url`` or ``page_url``.
        api_key: Needed for the "mine" and "bookmarked" scopes.

    Returns:
        See ``parse_listing``.
    """
    return parse_listing(api._request("GET", url, api_key=api_key))


def fetch_cover(uuid: str, cache_dir: str, asset_types: tuple[str, ...] | list[str] = (), api_key: str = "") -> str:
    """Download a collection's cover thumbnail, reusing a cached one.

    Args:
        uuid: Collection uuid.
        cache_dir: Directory of cover files.
        asset_types: Preferred asset types, see ``cover_url``.
        api_key: Lets private collections show their cover.

    Returns:
        The cover file path, or '' when the collection has no thumbnail.
    """
    os.makedirs(cache_dir, exist_ok=True)
    for name in os.listdir(cache_dir):
        if name.startswith(uuid + "."):
            return os.path.join(cache_dir, name)
    url = cover_url(api._request("GET", collections_url(f"{uuid}/preview/"), api_key=api_key), asset_types)
    if not url.startswith(("https://", "http://")):
        return ""
    extension = os.path.splitext(urllib.parse.urlparse(url).path)[1] or ".jpg"
    path = os.path.join(cache_dir, uuid + extension)
    partial = path + ".part"
    request = urllib.request.Request(url, headers=dict(api._DEFAULT_HEADERS))
    with urllib.request.urlopen(request, timeout=30) as response, open(partial, "wb") as out:  # nosec B310
        out.write(response.read())
    os.replace(partial, path)
    return path


def set_bookmark(uuid: str, bookmarked: bool, api_key: str) -> None:
    """Bookmark a collection, or remove its bookmark.

    Args:
        uuid: Collection uuid.
        bookmarked: True to bookmark.
        api_key: The logged-in user's key.
    """
    try:
        api._request("PUT" if bookmarked else "DELETE", collections_url(f"{uuid}/bookmark/"), api_key=api_key)
    except json.JSONDecodeError:
        pass  # 204 No Content
