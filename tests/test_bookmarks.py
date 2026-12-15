"""Bookmark sync must load every page of the account's bookmarks."""

import unittest
from unittest.mock import patch

from bk_maya.core import bookmarks, client_lib


class BookmarksPaginationTest(unittest.TestCase):
    def setUp(self):
        self.callbacks = {}
        self.urls = []
        for target, attr, value in (
            (bookmarks.auth, "is_logged_in", lambda: True),
            (bookmarks.auth, "get_api_key", lambda: "key"),
            (client_lib, "ensure_running", lambda: None),
            (client_lib, "asset_search", self._fake_search),
        ):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        tempdir = patch("bk_maya.core.search.get_tempdir", lambda _t: "tmp")
        tempdir.start()
        self.addCleanup(tempdir.stop)
        self.addCleanup(bookmarks.clear)

    def _fake_search(self, *, urlquery, **_kwargs):
        self.urls.append(urlquery)
        return f"task{len(self.urls)}"

    def _deliver(self, task_id, ids, nxt=""):
        on_result, _on_error = client_lib.search_registry.pop(task_id)
        on_result({"results": [{"id": i} for i in ids], "next": nxt})

    def test_follows_next_until_all_pages_loaded(self):
        bookmarks.refresh()
        self.assertIn("bookmarks_rating:1", self.urls[0])
        self._deliver("task1", ["a", "b"], nxt="https://next/page2")
        self.assertFalse(bookmarks.is_bookmarked("a"))  # applied only when complete
        self.assertEqual(self.urls[1], "https://next/page2")
        self._deliver("task2", ["c"])
        self.assertEqual(bookmarks.all_ids(), {"a", "b", "c"})
        self.assertTrue(bookmarks.is_loaded())

    def test_newer_refresh_supersedes_in_flight_one(self):
        bookmarks.refresh()
        bookmarks.refresh()
        self._deliver("task1", ["stale"])
        self.assertFalse(bookmarks.is_loaded())
        self._deliver("task2", ["fresh"])
        self.assertEqual(bookmarks.all_ids(), {"fresh"})


if __name__ == "__main__":
    unittest.main()
