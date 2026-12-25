"""Behavior tests for the review/archived/conflict statuses, the v4 migration and the 24h archive rule."""
import os, sqlite3, sys, unittest
sys.path.insert(0, os.path.dirname(__file__))
from test_ontrack import OnTrackCase, cat


class MigrationV4Tests(OnTrackCase):
    def make_v3(self):
        os.makedirs(os.path.dirname(self.db_path))
        c = sqlite3.connect(self.db_path)
        c.executescript("""
            CREATE TABLE items (id TEXT PRIMARY KEY, collection TEXT NOT NULL, title TEXT NOT NULL,
              detail TEXT NOT NULL DEFAULT '', type TEXT NOT NULL DEFAULT 'reminder' CHECK (type IN ('reminder','instruction')),
              message TEXT NOT NULL DEFAULT '', due_date TEXT NOT NULL, remind_at TEXT, reminded INTEGER NOT NULL DEFAULT 0,
              followup INTEGER NOT NULL DEFAULT 0, question TEXT NOT NULL DEFAULT 'Did you get to it?', ask_at TEXT, cron_job_id TEXT,
              retry_delay_min INTEGER NOT NULL DEFAULT 0, retry_max INTEGER NOT NULL DEFAULT 2,
              status TEXT NOT NULL DEFAULT 'upcoming' CHECK (status IN ('upcoming','asked','done','open','failed')),
              added TEXT, updated TEXT);
            CREATE TABLE item_events (id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL, ts TEXT NOT NULL,
              event TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
            INSERT INTO items (id, collection, title, due_date, retry_delay_min, retry_max, status)
              VALUES ('x', 'fights', 'Old fight', '2027-01-01', 15, 4, 'open');
            INSERT INTO item_events (item_id, ts, event) VALUES ('x', '2026-12-01 10:00:00', 'status_set');
            PRAGMA user_version=3;
        """)
        c.commit(); c.close()

    def test_v3_migrates_keeping_rows_events_and_settings(self):
        self.make_v3()
        self.assertIn("Old fight", self.run_cli("list"))
        self.assertEqual(self.sql("PRAGMA user_version")[0][0], 8)
        self.assertEqual(self.sql("SELECT retry_delay_min, retry_max, status FROM items")[0], (15, 4, "open"))
        self.assertEqual(self.sql("SELECT count(*) FROM item_events")[0][0], 1)

    def test_migration_takes_a_backup_first(self):
        self.make_v3()
        self.run_cli("list")
        old = os.path.join(os.path.dirname(self.db_path), "old")
        backups = [f for f in os.listdir(old) if f.startswith("ontrack.pre-v")]
        self.assertEqual(len(backups), 1)
        b = sqlite3.connect(os.path.join(old, backups[0]))
        self.assertEqual(b.execute("PRAGMA user_version").fetchone()[0], 3)
        b.close()

    def test_new_database_accepts_all_statuses(self):
        self.run_cli("add", "misc", "2999-01-01", "X", "--no-remind")
        iid = self.sql("SELECT id FROM items")[0][0]
        for s in ("review", "archived", "done", "open", "upcoming"):
            self.run_cli("set", iid, s)
            self.assertEqual(self.sql("SELECT status FROM items")[0][0], s)
        self.sql("UPDATE items SET status='conflict'")  # only the sync sets this; the table must allow it


class ReviewTests(OnTrackCase):
    def test_done_with_review_flag_waits_for_the_user(self):
        iid = self.add_instruction()
        self.run_cli("start", iid)
        self.run_cli("done", iid, "clock offset is 3s", "--review")
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "review")
        self.assertIn("succeeded", self.run_cli("log", iid))

    def test_approving_a_review_marks_it_done(self):
        iid = self.add_instruction()
        self.run_cli("done", iid, "x", "--review")
        self.run_cli("set", iid, "done")
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "done")


class ArchiveRuleTests(OnTrackCase):
    def asked_item(self):
        self.run_cli("add", "fights", cat(days=-2).strftime("%Y-%m-%d"), "Fight", "--followup", "--no-remind", "--asks", "1")
        self.assertIn("FOLLOWUP", self.run_cli("tick"))
        return self.sql("SELECT id FROM items")[0][0]

    def set_followup_age(self, hours):
        ts = cat(-hours * 60).strftime("%Y-%m-%d %H:%M:%S")
        self.sql("UPDATE item_events SET ts=? WHERE event='followup_sent'", ts)

    def test_unanswered_followup_is_archived_after_24h(self):
        iid = self.asked_item()
        self.set_followup_age(25)
        out = self.run_cli("tick")
        self.assertIn("ARCHIVED", out)
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "archived")
        self.assertIn("archived", self.run_cli("log", iid))

    def test_followup_within_24h_is_left_alone(self):
        self.asked_item()
        self.set_followup_age(23)
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "asked")

    def test_answered_followup_is_not_archived(self):
        iid = self.asked_item()
        self.run_cli("set", iid, "open")
        self.set_followup_age(48)
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "open")


class DeferralTests(OnTrackCase):
    def item(self):
        self.run_cli("add", "fights", "2999-01-01", "Fight", "--no-remind")
        return self.sql("SELECT id FROM items")[0][0]

    def test_first_deferral_parks_the_item(self):
        iid = self.item()
        self.run_cli("set", iid, "open")
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "open")

    def test_second_deferral_archives_it(self):
        iid = self.item()
        self.run_cli("set", iid, "open")
        self.run_cli("set", iid, "upcoming")
        out = self.run_cli("set", iid, "open")
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "archived")
        self.assertIn("archived", out)
        self.assertIn("archived", self.run_cli("log", iid))

    def test_other_statuses_do_not_count_as_deferrals(self):
        iid = self.item()
        for s in ("done", "upcoming", "review", "upcoming"):
            self.run_cli("set", iid, s)
        self.run_cli("set", iid, "open")
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "open")


if __name__ == "__main__":
    unittest.main()


class ConflictCliTests(OnTrackCase):
    def item(self):
        self.run_cli("add", "fights", "2999-01-01", "Fight", "--no-remind")
        return self.sql("SELECT id FROM items")[0][0]

    def status(self):
        return self.sql("SELECT status FROM items")[0][0]

    def test_conflict_records_both_sides_and_freezes_the_item(self):
        iid = self.item()
        self.run_cli("conflict", iid, "archived", "open")
        self.assertEqual(self.status(), "conflict")
        self.assertIn("ours=archived theirs=open", self.run_cli("log", iid))
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')

    def test_resolve_keep_ours_and_keep_theirs(self):
        iid = self.item()
        self.run_cli("conflict", iid, "archived", "done")
        self.run_cli("resolve", iid, "ours")
        self.assertEqual(self.status(), "archived")
        self.run_cli("conflict", iid, "archived", "done")
        self.run_cli("resolve", iid, "theirs", "--via", "notion")
        self.assertEqual(self.status(), "done")
        self.assertIn("conflict_resolved", self.run_cli("log", iid))

    def test_resolve_needs_a_conflict(self):
        iid = self.item()
        r = self.run_cli("resolve", iid, "ours", ok=False)
        self.assertEqual(self.status(), "upcoming")

    def test_set_via_is_logged_and_still_counts_deferrals(self):
        iid = self.item()
        self.run_cli("set", iid, "open", "--via", "notion")
        self.assertIn("open via notion", self.run_cli("log", iid))
        self.run_cli("set", iid, "upcoming", "--via", "notion")
        self.run_cli("set", iid, "open", "--via", "notion")
        self.assertEqual(self.status(), "archived")

    def test_ignored_notion_edit_can_be_logged(self):
        iid = self.item()
        self.run_cli("event", iid, "notion_edit_ignored", "instruction items are managed by BMO")
        self.assertIn("notion_edit_ignored", self.run_cli("log", iid))


class OtherStatusTests(OnTrackCase):
    def add(self, *extra):
        out = self.run_cli("add", "watch-list", "2026-12-06", "Film", "--no-remind", *extra)
        return out.split()[1]

    def status(self):
        return self.sql("SELECT status FROM items")[0][0]

    def test_item_can_be_added_as_other(self):
        self.add("--status", "other")
        self.assertEqual(self.status(), "other")

    def test_other_items_are_never_asked_or_archived(self):
        self.run_cli("add", "watch-list", cat(days=-9).strftime("%Y-%m-%d"), "Film", "--status", "other", "--followup")
        self.sql("UPDATE items SET remind_at='2000-01-01 09:00'")
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')
        self.assertEqual(self.status(), "other")

    def test_other_can_move_to_any_status_and_back(self):
        iid = self.add("--status", "other")
        for s in ("done", "other", "upcoming", "other"):
            self.run_cli("set", iid, s)
            self.assertEqual(self.status(), s)

    def test_v5_database_migrates_keeping_rows(self):
        os.makedirs(os.path.dirname(self.db_path))
        c = sqlite3.connect(self.db_path)
        c.executescript("""
            CREATE TABLE items (id TEXT PRIMARY KEY, collection TEXT NOT NULL, title TEXT NOT NULL,
              detail TEXT NOT NULL DEFAULT '', type TEXT NOT NULL DEFAULT 'reminder' CHECK (type IN ('reminder','instruction')),
              message TEXT NOT NULL DEFAULT '', due_date TEXT NOT NULL, remind_at TEXT, reminded INTEGER NOT NULL DEFAULT 0,
              followup INTEGER NOT NULL DEFAULT 0, question TEXT NOT NULL DEFAULT 'Did you get to it?', ask_at TEXT, cron_job_id TEXT,
              retry_delay_min INTEGER NOT NULL DEFAULT 0, retry_max INTEGER NOT NULL DEFAULT 2,
              asks INTEGER NOT NULL DEFAULT 2, ask_every_h INTEGER NOT NULL DEFAULT 24,
              status TEXT NOT NULL DEFAULT 'upcoming' CHECK (status IN ('upcoming','asked','done','open','failed','review','archived','conflict')),
              added TEXT, updated TEXT);
            INSERT INTO items (id, collection, title, due_date, asks, ask_every_h, retry_max, status)
              VALUES ('x', 'fights', 'Old', '2027-01-01', 3, 12, 5, 'review');
            PRAGMA user_version=5;
        """)
        c.commit(); c.close()
        self.run_cli("set", "x", "other")
        self.assertEqual(self.sql("SELECT asks, ask_every_h, retry_max, status FROM items")[0], (3, 12, 5, "other"))
        self.assertEqual(self.sql("PRAGMA user_version")[0][0], 8)


class EditTitleDetailTests(OnTrackCase):
    def item(self, title="Old title", **kw):
        out = self.run_cli("add", "fights", "2999-01-01", title, "--no-remind", **{})
        return out.split()[1]

    def test_title_and_detail_can_be_changed(self):
        iid = self.item()
        self.run_cli("edit", iid, "--title", "New title", "--detail", "co-main added")
        self.assertEqual(self.sql("SELECT title, detail FROM items")[0], ("New title", "co-main added"))
        self.assertIn("card_changed", self.run_cli("log", iid))

    def test_empty_detail_clears_it(self):
        iid = self.item()
        self.run_cli("edit", iid, "--detail", "x")
        self.run_cli("edit", iid, "--detail", "")
        self.assertEqual(self.sql("SELECT detail FROM items")[0][0], "")

    def test_duplicate_title_on_the_same_date_and_collection_is_rejected(self):
        self.item("Fight A")
        iid_b = self.item("Fight B")
        self.run_cli("edit", iid_b, "--title", "Fight A", ok=False)
        self.assertEqual(self.sql("SELECT title FROM items WHERE id=?", iid_b)[0][0], "Fight B")

    def test_edit_with_no_title_or_detail_does_not_log_card_changed(self):
        iid = self.item()
        self.run_cli("edit", iid, "--message", "x")
        self.assertNotIn("card_changed", self.run_cli("log", iid))


class MaxDeferralsTests(OnTrackCase):
    def item(self, *extra):
        out = self.run_cli("add", "misc", "2999-01-01", "X", "--no-remind", *extra)
        return out.split()[1]

    def status(self):
        return self.sql("SELECT status FROM items")[0][0]

    def test_default_is_unchanged_two_deferrals_archive(self):
        iid = self.item()
        self.run_cli("set", iid, "open"); self.run_cli("set", iid, "upcoming")
        self.run_cli("set", iid, "open")
        self.assertEqual(self.status(), "archived")

    def test_max_deferrals_zero_never_archives(self):
        iid = self.item("--max-deferrals", "0")
        for _ in range(5):
            self.run_cli("set", iid, "open"); self.run_cli("set", iid, "upcoming")
        self.run_cli("set", iid, "open")
        self.assertEqual(self.status(), "open")

    def test_max_deferrals_can_be_set_lower(self):
        iid = self.item("--max-deferrals", "1")
        self.run_cli("set", iid, "open")
        self.assertEqual(self.status(), "archived")

    def test_edit_changes_max_deferrals(self):
        iid = self.item()
        self.run_cli("edit", iid, "--max-deferrals", "0")
        self.run_cli("set", iid, "open"); self.run_cli("set", iid, "upcoming")
        self.run_cli("set", iid, "open")
        self.assertEqual(self.status(), "open")

    def test_negative_max_deferrals_is_rejected(self):
        self.run_cli("add", "misc", "2999-01-01", "X", "--max-deferrals", "-1", ok=False)
        self.assertEqual(self.sql("SELECT count(*) FROM items")[0][0], 0)

    def test_v6_database_migrates_and_keeps_the_default_behaviour(self):
        os.makedirs(os.path.dirname(self.db_path))
        c = sqlite3.connect(self.db_path)
        c.executescript("""
            CREATE TABLE items (id TEXT PRIMARY KEY, collection TEXT NOT NULL, title TEXT NOT NULL,
              detail TEXT NOT NULL DEFAULT '', type TEXT NOT NULL DEFAULT 'reminder', message TEXT NOT NULL DEFAULT '',
              due_date TEXT NOT NULL, remind_at TEXT, reminded INTEGER NOT NULL DEFAULT 0,
              followup INTEGER NOT NULL DEFAULT 0, question TEXT NOT NULL DEFAULT 'Did you get to it?', ask_at TEXT, cron_job_id TEXT,
              retry_delay_min INTEGER NOT NULL DEFAULT 0, retry_max INTEGER NOT NULL DEFAULT 2,
              asks INTEGER NOT NULL DEFAULT 2, ask_every_h INTEGER NOT NULL DEFAULT 24,
              status TEXT NOT NULL DEFAULT 'upcoming', added TEXT, updated TEXT);
            INSERT INTO items (id, collection, title, due_date, status) VALUES ('x', 'misc', 'Old', '2027-01-01', 'upcoming');
            PRAGMA user_version=6;
        """)
        c.commit(); c.close()
        self.run_cli("set", "x", "open")
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "open")
        self.assertEqual(self.sql("PRAGMA user_version")[0][0], 8)


class TagTests(OnTrackCase):
    def tags(self):
        return self.sql("SELECT tags FROM items")[0][0]

    def test_tags_are_normalized_on_add(self):
        self.run_cli("add", "authors", "2026-12-24", "X", "--no-remind", "--tags", "Philosophy, African, philosophy")
        self.assertEqual(self.tags(), "african,philosophy")

    def test_no_tags_means_empty_string(self):
        self.run_cli("add", "misc", "2999-01-01", "X", "--no-remind")
        self.assertEqual(self.tags(), "")

    def test_edit_replaces_tags(self):
        out = self.run_cli("add", "misc", "2999-01-01", "X", "--no-remind")
        iid = out.split()[1]
        self.run_cli("edit", iid, "--tags", "a,b")
        self.assertEqual(self.tags(), "a,b")
        self.run_cli("edit", iid, "--tags", "")
        self.assertEqual(self.tags(), "")

    def test_list_filters_by_exact_tag_not_a_substring(self):
        self.run_cli("add", "authors", "2026-12-24", "A", "--no-remind", "--tags", "african")
        self.run_cli("add", "authors", "2026-12-24", "B", "--no-remind", "--tags", "african,philosophy")
        self.run_cli("add", "authors", "2026-12-24", "C", "--no-remind", "--tags", "north-african")
        out = self.run_cli("list", "--tag", "african")
        self.assertIn("A", out); self.assertIn("B", out)
        self.assertNotIn("C ", out)
        self.assertNotIn("north-african", out)

    def test_list_tag_combines_with_collection(self):
        self.run_cli("add", "authors", "2026-12-24", "A", "--no-remind", "--tags", "philosophy")
        self.run_cli("add", "misc", "2999-01-01", "B", "--no-remind", "--tags", "philosophy")
        out = self.run_cli("list", "--collection", "authors", "--tag", "philosophy")
        self.assertIn("A", out); self.assertNotIn("B", out)
