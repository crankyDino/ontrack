"""Behavior tests for scripts/notion_sync.py using a fake Notion API and fake OnTrack side."""
import importlib.util, os, unittest

spec = importlib.util.spec_from_file_location("notion_sync", os.path.join(os.path.dirname(__file__), "..", "scripts", "notion_sync.py"))
ns = importlib.util.module_from_spec(spec); spec.loader.exec_module(ns)


class FakeNotion:
    """Holds pages as {page_id: {oid, status, archived, name}}; understands query, create and patch."""
    def __init__(self):
        self.pages, self.n = {}, 0

    def call(self, method, path, body=None):
        if path.endswith("/query"):
            return {"results": [{"id": pid, "archived": p["archived"], "properties": {
                "OnTrack ID": {"rich_text": [{"plain_text": p["oid"]}] if p["oid"] else []},
                "Status": {"status": {"name": p["status"]}},
                "Name": {"title": [{"plain_text": p.get("name", "")}]},
                "Due": {"date": {"start": p["due"]} if p.get("due") else None},
                "Collection": {"select": {"name": p["collection"]} if p.get("collection") else None},
                "Summary": {"rich_text": [{"plain_text": p.get("summary", "")}] if p.get("summary") else []},
                "Remind at": {"date": {"start": p["remind"]} if p.get("remind") else None}}}
                for pid, p in self.pages.items()], "has_more": False}
        if method == "POST" and path == "pages":
            self.n += 1
            pr = body["properties"]
            self.pages[f"p{self.n}"] = self.read(pr, archived=False)
            return {}
        if method == "PATCH":
            pid = path.split("/")[1]
            if body.get("archived"):
                self.pages[pid]["archived"] = True
            else:
                self.pages[pid].update(self.read(body["properties"], archived=False))
            return {}
        raise AssertionError((method, path))

    @staticmethod
    def read(pr, archived):
        return {"oid": pr["OnTrack ID"]["rich_text"][0]["text"]["content"], "status": pr["Status"]["status"]["name"],
                "name": pr["Name"]["title"][0]["text"]["content"], "archived": archived}

    def by_oid(self, oid):
        return [p for p in self.pages.values() if p["oid"] == oid and not p["archived"]]

    def edit(self, oid, status):  # the user drags a card
        self.by_oid(oid)[0]["status"] = status

    def delete(self, oid):
        self.by_oid(oid)[0]["archived"] = True


class FakeOps:
    """Stands in for the OnTrack CLI: a dict of statuses plus a log of what was asked of it."""
    def __init__(self, items):
        self.items, self.log, self.sides, self.added = items, [], {}, []

    def add_item(self, u):
        iid = f"new{len(self.added) + 1}"
        self.added.append(u); self.items[iid] = "upcoming"
        return row(iid, "upcoming")

    def added_ids(self):
        return {f"new{i + 1}" for i in range(len(self.added))}

    def apply(self, iid, status):
        self.log.append(("set", iid, status)); self.items[iid] = status; return status

    def mark_conflict(self, iid, ours, theirs):
        self.log.append(("conflict", iid, ours, theirs)); self.sides[iid] = (ours, theirs); self.items[iid] = "conflict"

    def conflict_sides(self, iid):
        return self.sides[iid]

    def resolve(self, iid, keep):
        self.items[iid] = self.sides[iid][0 if keep == "ours" else 1]; self.log.append(("resolve", iid, keep)); return self.items[iid]

    def note_ignored(self, iid, detail):
        self.log.append(("ignored", iid))


def row(iid="a", status="upcoming", type="reminder"):
    return dict(id=iid, collection="fights", title="T", detail="", type=type, due_date="2026-12-12", remind_at=None, status=status)


class Harness:
    def __init__(self, status="upcoming", type="reminder"):
        self.api, self.state, self.items = FakeNotion(), {}, {"a": status}
        self.ops, self.type = FakeOps(self.items), type

    def run(self):
        rows = [row(i, st, self.type if i == "a" else "reminder") for i, st in self.items.items() if i not in self.ops.added_ids()]
        n, self.state = ns.sync(self.api, "db", rows, "UTC", self.state, self.ops)
        return n


class MappingTests(unittest.TestCase):
    def test_every_status_has_a_board_name(self):
        for s in ("upcoming", "asked", "done", "open", "failed", "review", "archived", "conflict", "other"):
            self.assertIn(s, ns.STATUS)

    def test_remind_at_carries_timezone_and_clears_when_absent(self):
        r = row(); r["remind_at"] = "2026-12-11 09:00"
        self.assertEqual(ns.properties(r, "Etc/GMT-2")["Remind at"]["date"], {"start": "2026-12-11T09:00", "time_zone": "Etc/GMT-2"})
        self.assertIsNone(ns.properties(row(), "UTC")["Remind at"]["date"])


class OneWayTests(unittest.TestCase):
    def test_new_item_is_created_then_left_alone(self):
        h = Harness()
        self.assertEqual(h.run()["created"], 1)
        n = h.run()
        self.assertEqual((n["created"], n["updated"], n["unchanged"]), (0, 0, 1))

    def test_local_change_is_pushed(self):
        h = Harness(); h.run()
        h.items["a"] = "done"
        self.assertEqual(h.run()["updated"], 1)
        self.assertEqual(h.api.by_oid("a")[0]["status"], "done")

    def test_deleted_page_is_recreated(self):
        h = Harness(); h.run(); h.api.delete("a")
        self.assertEqual(h.run()["created"], 1)

    def test_old_state_format_is_accepted(self):
        h = Harness(); h.run()
        h.state = {"a": h.state["a"]["digest"]}
        n = h.run()
        self.assertEqual(n["unchanged"], 1)


class NotionEditTests(unittest.TestCase):
    def test_dragging_to_done_updates_ontrack(self):
        h = Harness(); h.run()
        h.api.edit("a", "done")
        n = h.run()
        self.assertEqual(n["applied"], 1)
        self.assertEqual(h.items["a"], "done")
        self.assertEqual(h.run()["unchanged"], 1)  # no echo on the next run

    def test_deferral_that_archives_is_pushed_back_as_archived(self):
        h = Harness(); h.run()
        h.api.edit("a", "parked")
        h.ops.apply = lambda iid, st: (h.items.__setitem__(iid, "archived"), "archived")[1]  # CLI archives on the 2nd deferral
        h.run()
        self.assertEqual(h.api.by_oid("a")[0]["status"], "archived")

    def test_dragging_to_other_and_back_is_accepted(self):
        h = Harness(); h.run()
        h.api.edit("a", "other")
        self.assertEqual(h.run()["applied"], 1)
        self.assertEqual(h.items["a"], "other")
        h.api.edit("a", "done")
        h.run()
        self.assertEqual(h.items["a"], "done")

    def test_system_owned_statuses_are_ignored_and_restored(self):
        for dragged in ("in-progress", "failed", "conflict"):
            h = Harness(); h.run()
            h.api.edit("a", dragged)
            n = h.run()
            self.assertEqual(n["ignored"], 1, dragged)
            self.assertEqual(h.items["a"], "upcoming")
            self.assertEqual(h.api.by_oid("a")[0]["status"], "not started")

    def test_instruction_edits_are_ignored_and_restored(self):
        h = Harness(type="instruction"); h.run()
        h.api.edit("a", "done")
        self.assertEqual(h.run()["ignored"], 1)
        self.assertEqual(h.items["a"], "upcoming")
        self.assertEqual(h.api.by_oid("a")[0]["status"], "not started")


class AdoptTests(unittest.TestCase):
    def card(self, h, **kw):
        h.api.n += 1
        h.api.pages[f"c{h.api.n}"] = {"oid": "", "status": "not started", "name": "Buy lens", "archived": False, **kw}

    def test_new_card_becomes_an_item_and_gets_its_id_written_back(self):
        h = Harness(); h.run()
        self.card(h, due="2026-12-20", collection="shop", summary="35mm", remind="2026-12-19T09:00:00.000+02:00")
        n = h.run()
        self.assertEqual(n["adopted"], 1)
        u = h.ops.added[0]
        self.assertEqual((u["title"], u["due"], u["collection"], u["detail"]), ("Buy lens", "2026-12-20", "shop", "35mm"))
        self.assertEqual(len(h.api.by_oid("new1")), 1)  # the card now carries an OnTrack ID

    def test_adopted_card_is_not_adopted_twice(self):
        h = Harness(); h.run(); self.card(h)
        h.run()
        self.assertEqual(h.run()["adopted"], 0)
        self.assertEqual(len(h.ops.added), 1)

    def test_nameless_cards_are_left_alone(self):
        h = Harness(); h.run(); self.card(h, name="  ")
        self.assertEqual(h.run()["adopted"], 0)


class RealCliAdoptTests(unittest.TestCase):
    """CliOps.add_item against the real OnTrack CLI and a throwaway database."""
    def setUp(self):
        import tempfile
        self.home = tempfile.TemporaryDirectory(); self.addCleanup(self.home.cleanup)
        cli = os.path.join(os.path.dirname(__file__), "..", "src", "ontrack.py")
        self.db = os.path.join(self.home.name, "home", "data", "ontrack.db")
        self.ops = ns.CliOps(cli, self.db, {**os.environ, "HERMES_HOME": self.home.name, "ONTRACK_TZ": "Etc/GMT-2"})

    def card(self, **kw):
        return {"page_id": "p", "status": "not started", "title": "Buy lens", "due": "2026-12-20", "remind_at": None,
                "collection": None, "detail": "", **kw}

    def test_defaults_for_a_bare_card(self):
        r = self.ops.add_item(self.card())
        self.assertEqual((r["collection"], r["due_date"], r["remind_at"], r["status"], r["followup"]), ("notion", "2026-12-20", None, "upcoming", 1))

    def test_remind_at_is_converted_to_local_time_and_status_is_kept(self):
        r = self.ops.add_item(self.card(remind_at="2026-12-19T07:30:00.000+00:00", status="done", collection="shop"))
        self.assertEqual((r["remind_at"], r["status"], r["collection"]), ("2026-12-19 09:30", "done", "shop"))

    def test_same_title_and_date_gets_a_suffix_instead_of_failing(self):
        self.ops.add_item(self.card())
        r = self.ops.add_item(self.card())
        self.assertEqual(r["title"], "Buy lens (notion)")


class ConflictTests(unittest.TestCase):
    def conflicted(self):
        h = Harness(); h.run()
        h.api.edit("a", "parked")      # you: parked (open)
        h.items["a"] = "archived"      # tick: archived
        n = h.run()
        self.assertEqual(n["conflicts"], 1)
        return h

    def test_divergent_changes_open_a_two_page_conflict(self):
        h = self.conflicted()
        self.assertEqual(h.items["a"], "conflict")
        names = sorted(p["name"] for p in h.api.pages.values() if not p["archived"])
        self.assertEqual(names, ["[notion: open] T", "[ours: archived] T"])
        self.assertEqual({p["status"] for p in h.api.pages.values()}, {"conflict"})

    def test_conflict_is_stable_until_the_user_acts(self):
        h = self.conflicted()
        n = h.run()
        self.assertEqual((n["conflicts"], n["resolved"], n["created"]), (0, 0, 0))
        self.assertEqual(len([p for p in h.api.pages.values() if not p["archived"]]), 2)

    def test_deleting_the_notion_copy_keeps_ours(self):
        h = self.conflicted()
        h.api.delete("a#notion")
        self.assertEqual(h.run()["resolved"], 1)
        self.assertEqual(h.items["a"], "archived")
        live = [p for p in h.api.pages.values() if not p["archived"]]
        self.assertEqual([(p["name"], p["status"]) for p in live], [("T", "archived")])

    def test_deleting_our_copy_keeps_theirs(self):
        h = self.conflicted()
        h.api.delete("a")
        self.assertEqual(h.run()["resolved"], 1)
        self.assertEqual(h.items["a"], "open")
        live = [p for p in h.api.pages.values() if not p["archived"]]
        self.assertEqual([(p["name"], p["status"], p["oid"]) for p in live], [("T", "parked", "a")])

    def test_resolving_in_chat_cleans_up_the_extra_page(self):
        h = self.conflicted()
        h.items["a"] = "done"  # `resolve` run from Discord
        h.run()
        live = [p for p in h.api.pages.values() if not p["archived"]]
        self.assertEqual([(p["oid"], p["status"]) for p in live], [("a", "done")])

    def test_both_moving_to_the_same_status_is_not_a_conflict(self):
        h = Harness(); h.run()
        h.api.edit("a", "done"); h.items["a"] = "done"
        n = h.run()
        self.assertEqual((n["conflicts"], n["applied"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
