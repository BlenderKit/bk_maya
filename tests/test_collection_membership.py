"""Adding assets to collections, against a fake collections API."""

import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from bk_maya.core import collection_membership as membership


class FakeServer:
    """The parts of the collections API the module uses."""

    def __init__(self):
        self.collections = {
            "ropes": {"title": "Ropes", "assets": ["a1", "a2"], "revision": 1},
            "ships": {"title": "ships", "assets": [], "revision": 1},
        }
        self.foreign = ["theirs"]
        self.conflicts = 0
        self.refuse = ""
        self.puts = []

    def send(self, method, path, api_key, data=None):
        if "?" in path:
            return self._listing(*path.split("?"))
        if method == "POST":
            self.collections["new"] = {"title": data["title"], "assets": [], "revision": 1}
            return {"uuid": "new", "title": data["title"]}
        collection = self.collections[path.split("/")[0]]
        if method == "PUT":
            self.puts.append(data)
            if self.refuse:
                raise self.error(400, {"detail": {"asset_uuids": [self.refuse]}})
            if self.conflicts:
                self.conflicts -= 1
                collection["assets"].append(f"other{self.conflicts}")
                collection["revision"] += 1
                raise self.error(409, {"detail": "The collection changed."})
            assert data["revision"] == collection["revision"]
            collection["assets"] = data["asset_uuids"]
            collection["revision"] += 1
        return {"revision": collection["revision"], "assetUuids": list(collection["assets"])}

    def _listing(self, path, query):
        if path.startswith("containing/"):
            asset = path.split("/")[1]
            ids = self.foreign + [i for i, c in self.collections.items() if asset in c["assets"]]
            return {"results": [{"uuid": i} for i in ids]}
        ids = sorted(self.collections, reverse=True)
        page = 1 if "page=2" in query else 0
        half = (len(ids) + 1) // 2
        results = [
            {"uuid": i, "title": self.collections[i]["title"], "itemCount": len(self.collections[i]["assets"])}
            for i in (ids[half:] if page else ids[:half])
        ]
        return {"results": results, "next": "" if page else "https://proxy.test/x/?page=2&scope=mine"}

    @staticmethod
    def error(code, body):
        return urllib.error.HTTPError("url", code, "refused", {}, io.BytesIO(json.dumps(body).encode()))


class CollectionMembershipTest(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        patcher = patch.object(membership, "_send", self.server.send)
        patcher.start()
        self.addCleanup(patcher.stop)
        membership.clear_cache()

    def test_load_ticks_the_users_collections_with_the_asset(self):
        entries = membership.load("a1", "key")
        self.assertEqual(
            [(e["id"], e["count"], e["contains"]) for e in entries],
            [("ropes", 2, True), ("ships", 0, False)],
        )

    def test_adding_and_removing_keep_the_other_assets(self):
        self.assertEqual(membership.set_in_collection("ropes", "a3", True, "key"), 3)
        self.assertEqual(self.server.collections["ropes"]["assets"], ["a1", "a2", "a3"])
        self.assertEqual(membership.set_in_collection("ropes", "a1", False, "key"), 2)
        self.assertEqual(self.server.collections["ropes"]["assets"], ["a2", "a3"])

    def test_nothing_is_saved_when_the_asset_is_there_already(self):
        self.assertEqual(membership.set_in_collection("ropes", "a1", True, "key"), 2)
        self.assertEqual(self.server.puts, [])

    def test_changes_made_elsewhere_are_kept(self):
        self.server.conflicts = 2
        membership.set_in_collection("ropes", "a3", True, "key")
        self.assertEqual(self.server.collections["ropes"]["assets"], ["a1", "a2", "other1", "other0", "a3"])

    def test_endless_conflicts_are_reported(self):
        self.server.conflicts = 99
        with self.assertRaisesRegex(membership.CollectionError, "The collection changed"):
            membership.set_in_collection("ropes", "a3", True, "key")

    def test_the_servers_explanation_is_shown(self):
        self.server.refuse = "This collection has too many assets."
        with self.assertRaisesRegex(membership.CollectionError, "too many assets"):
            membership.set_in_collection("ropes", "a3", True, "key")

    def test_a_created_collection_has_the_asset(self):
        membership.create("Castle", "a1", "key")
        self.assertEqual(self.server.collections["new"], {"title": "Castle", "assets": ["a1"], "revision": 2})

    def test_loaded_collections_are_remembered_and_follow_changes(self):
        membership.load("a1", "key")
        self.server.collections["ships"]["title"] = "renamed elsewhere"
        self.assertEqual(membership.load("a1", "key")[1]["title"], "ships")
        membership.set_in_collection("ships", "a1", True, "key")
        known = membership.cached("a1", "key")
        self.assertEqual((known[1]["count"], known[1]["contains"]), (1, True))
        self.assertIsNone(membership.cached("a1", "another user"))
        self.assertIsNone(membership.cached("a2", "key"))
        membership.create("Castle", "a1", "key")
        self.assertEqual(len(membership.load("a1", "key")), 3)
