"""Behavior tests for scripts/notion_sync.py using a fake Notion API."""
import importlib.util, os, unittest

spec = importlib.util.spec_from_file_location("notion_sync", os.path.join(os.path.dirname(__file__), "..", "scripts", "notion_sync.py"))
ns = importlib.util.module_from_spec(spec); spec.loader.exec_module(ns)


class Fake:
    def __init__(self, pages=None):
        self.calls, self.pages = [], pages or []

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        if path.endswith("/query"):
            return {"results": self.pages, "has_more": False}
        return {}


def row(**kw):
    base = dict(id="a", collection="fights", title="T", detail="", type="reminder", due_date="2026-12-12",
                remind_at=None, status="upcoming")
    return {**base, **kw}


class SyncCase(unittest.TestCase):
    def test_status_mapping_covers_every_ontrack_status(self):
        for s in ("upcoming", "asked", "done", "open", "failed", "review", "archived", "conflict"):
            self.assertIn(s, ns.STATUS)

    def test_new_item_is_created_and_remembered(self):
        api = Fake()
        c, u, n, st = ns.sync(api, "db", [row()], "UTC", {})
        self.assertEqual((c, u, n), (1, 0, 0))
        self.assertIn(("POST", "pages"), api.calls)
        self.assertIn("a", st)

    def test_unchanged_item_makes_no_api_calls(self):
        _, _, _, st = ns.sync(Fake(), "db", [row()], "UTC", {})
        api = Fake()
        c, u, n, _ = ns.sync(api, "db", [row()], "UTC", st)
        self.assertEqual((c, u, n), (0, 0, 1))
        self.assertEqual(api.calls, [])

    def test_changed_item_updates_existing_page(self):
        _, _, _, st = ns.sync(Fake(), "db", [row()], "UTC", {})
        page = {"id": "p1", "archived": False, "properties": {"OnTrack ID": {"rich_text": [{"plain_text": "a"}]}}}
        api = Fake([page])
        c, u, _, _ = ns.sync(api, "db", [row(status="done")], "UTC", st)
        self.assertEqual((c, u), (0, 1))
        self.assertIn(("PATCH", "pages/p1"), api.calls)

    def test_remind_at_carries_timezone_and_clears_when_absent(self):
        p = ns.properties(row(remind_at="2026-12-11 09:00"), "Etc/GMT-2")
        self.assertEqual(p["Remind at"]["date"], {"start": "2026-12-11T09:00", "time_zone": "Etc/GMT-2"})
        self.assertIsNone(ns.properties(row(), "UTC")["Remind at"]["date"])


if __name__ == "__main__":
    unittest.main()
