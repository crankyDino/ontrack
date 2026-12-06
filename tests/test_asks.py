"""Behavior tests for repeat asks, quiet hours, the ask cap and the 24h archive rule."""
import os, subprocess, sys, unittest
sys.path.insert(0, os.path.dirname(__file__))
from test_ontrack import OnTrackCase, SCRIPT, cat


class AskTests(OnTrackCase):
    def setUp(self):
        super().setUp()
        self.run_cli("add", "todo", cat(days=-2).strftime("%Y-%m-%d"), "Thing", "--no-remind", *self.add_opts())
        self.iid = self.sql("SELECT id FROM items")[0][0]

    def add_opts(self):
        return []

    def age_asks(self, hours):
        ts = cat(-hours * 60).strftime("%Y-%m-%d %H:%M:%S")
        self.sql("UPDATE item_events SET ts=? WHERE event='followup_sent'", ts)

    def status(self):
        return self.sql("SELECT status FROM items")[0][0]

    def asks_sent(self):
        return self.sql("SELECT count(*) FROM item_events WHERE event='followup_sent'")[0][0]

    def tick_at(self, hhmm, day=None):
        day = day or cat().strftime("%Y-%m-%d")
        r = subprocess.run([sys.executable, "-I", SCRIPT, "tick"], capture_output=True, text=True,
                           env={**os.environ, "HERMES_HOME": self.home.name, "ONTRACK_ASK_HOURS": "8-20", "ONTRACK_NOW": f"{day} {hhmm}"})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()


class DefaultTwoAsks(AskTests):
    def test_defaults_are_two_asks_24h_apart(self):
        self.assertEqual(self.sql("SELECT asks, ask_every_h FROM items")[0], (2, 24))

    def test_second_ask_comes_24h_after_the_first(self):
        self.assertIn("ask 1 of 2", self.run_cli("tick"))
        self.age_asks(23)
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')
        self.age_asks(25)
        self.assertIn("ask 2 of 2", self.run_cli("tick"))
        self.assertEqual(self.status(), "asked")
        self.assertEqual(self.asks_sent(), 2)

    def test_archived_24h_after_the_last_ask(self):
        self.run_cli("tick"); self.age_asks(25); self.run_cli("tick")  # asks 1 and 2
        self.age_asks(23)
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')
        self.age_asks(25)
        self.assertIn("ARCHIVED", self.run_cli("tick"))
        self.assertEqual(self.status(), "archived")

    def test_any_answer_resets_the_count(self):
        self.run_cli("tick"); self.age_asks(25); self.run_cli("tick")
        self.run_cli("set", self.iid, "open")
        self.run_cli("ask-at", self.iid, cat(-1).strftime("%Y-%m-%d %H:%M"))
        self.assertIn("ask 1 of 2", self.run_cli("tick"))


class OneAskTests(AskTests):
    def add_opts(self):
        return ["--asks", "1"]

    def test_single_ask_archives_24h_after_it(self):
        self.run_cli("tick"); self.age_asks(25)
        self.assertIn("ARCHIVED", self.run_cli("tick"))


class CapAndFlagTests(OnTrackCase):
    def test_asks_above_the_cap_are_rejected(self):
        r = subprocess.run([sys.executable, "-I", SCRIPT, "add", "misc", "2999-01-01", "X", "--asks", "4"],
                           capture_output=True, text=True, env={**os.environ, "HERMES_HOME": self.home.name})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("at most 3", r.stderr)

    def test_three_asks_and_custom_interval_are_stored(self):
        self.run_cli("add", "misc", "2999-01-01", "X", "--asks", "3", "--ask-every", "48")
        self.assertEqual(self.sql("SELECT asks, ask_every_h FROM items")[0], (3, 48))

    def test_edit_changes_the_ask_settings(self):
        iid = self.run_cli("add", "misc", "2999-01-01", "X").split()[1]
        self.run_cli("edit", iid, "--asks", "1", "--ask-every", "12")
        self.assertEqual(self.sql("SELECT asks, ask_every_h FROM items")[0], (1, 12))

    def test_instructions_do_not_follow_up_by_default(self):
        self.run_cli("add", "misc", "2999-01-01", "Job", "--type", "instruction")
        self.assertEqual(self.sql("SELECT followup FROM items")[0][0], 0)

    def test_reminders_follow_up_by_default(self):
        self.run_cli("add", "misc", "2999-01-01", "Rent")
        self.assertEqual(self.sql("SELECT followup FROM items")[0][0], 1)


class QuietHoursTests(AskTests):
    def test_no_ask_at_night_then_asks_in_the_morning(self):
        day = cat().strftime("%Y-%m-%d")
        self.assertEqual(self.tick_at("02:00", day), '{"wakeAgent": false}')
        self.assertEqual(self.status(), "upcoming")
        self.assertIn("ask 1 of 2", self.tick_at("08:05", day))

    def test_no_ask_after_20h(self):
        self.assertEqual(self.tick_at("20:30"), '{"wakeAgent": false}')
        self.assertIn("FOLLOWUP", self.tick_at("19:55"))

    def test_archive_notice_also_waits_for_the_window(self):
        self.tick_at("10:00")
        day2 = cat(days=1).strftime("%Y-%m-%d")
        self.assertIn("ask 2 of 2", self.tick_at("10:05", day2))
        day3 = cat(days=2).strftime("%Y-%m-%d")
        self.assertEqual(self.tick_at("03:00", day3), '{"wakeAgent": false}')
        self.assertEqual(self.status(), "asked")
        self.assertIn("ARCHIVED", self.tick_at("10:10", day3))


class MigrationV5Tests(OnTrackCase):
    def test_v4_database_gets_the_ask_columns_and_a_backup(self):
        self.run_cli("add", "misc", "2999-01-01", "X")
        self.sql("ALTER TABLE items DROP COLUMN asks"); self.sql("ALTER TABLE items DROP COLUMN ask_every_h")
        self.sql("PRAGMA user_version=4")
        self.run_cli("list")
        self.assertEqual(self.sql("PRAGMA user_version")[0][0], 6)
        self.assertEqual(self.sql("SELECT asks, ask_every_h FROM items")[0], (2, 24))
        old = os.path.join(os.path.dirname(self.db_path), "old")
        self.assertTrue(any(f.startswith("ontrack.pre-v6") for f in os.listdir(old)))


if __name__ == "__main__":
    unittest.main()
