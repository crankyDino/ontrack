"""Behavior tests for the OnTrack CLI. Each test runs the real script against a throwaway database.

Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import os, sqlite3, subprocess, sys, tempfile, unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "src", "ontrack.py")
os.environ["ONTRACK_TZ"] = "Etc/GMT-2"
os.environ["ONTRACK_ASK_HOURS"] = "0-24"  # tests run at any time of day; quiet hours have their own tests
TZ = ZoneInfo("Etc/GMT-2")


def cat(delta_minutes=0, days=0):
    return datetime.now(TZ).replace(tzinfo=None) + timedelta(minutes=delta_minutes, days=days)


class OnTrackCase(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.db_path = os.path.join(self.home.name, "home", "data", "ontrack.db")

    def run_cli(self, *args, ok=True):
        r = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, text=True,
                           env={**os.environ, "HERMES_HOME": self.home.name})
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def sql(self, query, *params):
        c = sqlite3.connect(self.db_path)
        try:
            rows = c.execute(query, params).fetchall()
            c.commit()
            return rows
        finally:
            c.close()

    def past(self):
        return cat(-5).strftime("%Y-%m-%d %H:%M")

    def add_instruction(self, title="Job", **opts):
        args = ["add", "misc", cat().strftime("%Y-%m-%d"), title, "--type", "instruction",
                "--message", "do it", "--remind-at", self.past()]
        for k, v in opts.items():
            args += [f"--{k.replace('_', '-')}", str(v)]
        out = self.run_cli(*args)
        return out.split()[1]


class ReminderTests(OnTrackCase):
    def test_reminder_fires_once_then_is_silent(self):
        self.run_cli("add", "misc", cat().strftime("%Y-%m-%d"), "Rent", "--message", "Pay rent", "--remind-at", self.past())
        self.assertIn("REMINDER", self.run_cli("tick"))
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')

    def test_future_reminder_does_not_fire(self):
        self.run_cli("add", "misc", "2999-01-01", "Later", "--remind-at", "2999-01-01 09:00")
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')

    def test_reminder_with_no_followup_is_done_after_delivery(self):
        self.run_cli("add", "misc", cat().strftime("%Y-%m-%d"), "FYI", "--remind-at", self.past(), "--no-followup")
        self.run_cli("tick")
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "done")

    def test_reminder_waits_for_an_answer_by_default(self):
        self.run_cli("add", "misc", cat().strftime("%Y-%m-%d"), "Rent", "--remind-at", self.past())
        self.run_cli("tick")
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "upcoming")
        self.assertEqual(self.sql("SELECT followup FROM items")[0][0], 1)

    def test_cron_owned_item_is_not_sent_but_is_tracked(self):
        self.run_cli("add", "misc", cat().strftime("%Y-%m-%d"), "Precise", "--remind-at", self.past(), "--cron", "abc123", "--no-followup")
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')
        self.assertEqual(self.sql("SELECT event FROM item_events")[0][0], "cron_owned")
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "done")

    def test_overdue_reminder_is_marked_late(self):
        old = cat(-180).strftime("%Y-%m-%d %H:%M")
        self.run_cli("add", "misc", cat().strftime("%Y-%m-%d"), "Old", "--remind-at", old)
        self.assertIn("(sent late)", self.run_cli("tick"))


class FollowupTests(OnTrackCase):
    def test_followup_is_asked_once(self):
        two_days_ago = cat(days=-2).strftime("%Y-%m-%d")
        self.run_cli("add", "fights", two_days_ago, "Fight", "--followup", "--ask", "Did you watch it?", "--no-remind")
        self.assertIn("FOLLOWUP", self.run_cli("tick"))
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')

    def test_followup_waits_until_the_day_after(self):
        self.run_cli("add", "fights", cat().strftime("%Y-%m-%d"), "Fight", "--followup", "--no-remind")
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')

    def test_ask_at_asks_once_more_at_the_set_time(self):
        two_days_ago = cat(days=-2).strftime("%Y-%m-%d")
        iid = self.run_cli("add", "fights", two_days_ago, "Fight", "--followup", "--no-remind").split()[1]
        self.run_cli("tick")
        self.run_cli("set", iid, "open")
        self.run_cli("ask-at", iid, cat(-1).strftime("%Y-%m-%d %H:%M"))
        self.assertIn("FOLLOWUP", self.run_cli("tick"))
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')


class InstructionTests(OnTrackCase):
    def test_success_marks_done_and_logs(self):
        iid = self.add_instruction()
        self.assertIn("INSTRUCTION", self.run_cli("tick"))
        self.run_cli("start", iid)
        self.run_cli("done", iid, "all good")
        events = [e for (e,) in self.sql("SELECT event FROM item_events ORDER BY id")]
        self.assertEqual(events, ["fired", "started", "succeeded"])
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "done")

    def test_delay_zero_asks_instead_of_retrying(self):
        iid = self.add_instruction()
        self.run_cli("tick")
        self.run_cli("fail", iid, "boom")
        out = self.run_cli("tick")
        self.assertIn("FAILED", out)
        self.assertIn("boom", out)
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')

    def test_retries_then_escalates_after_max(self):
        iid = self.add_instruction(retry_delay=5, retry_max=2)
        for attempt in (1, 2, 3):
            self.assertIn(f"attempt {attempt} of 3", self.run_cli("tick"))
            self.run_cli("fail", iid, f"boom{attempt}")
            if attempt < 3:  # pretend the retry delay has passed
                self.run_cli("edit", iid, "--remind-at", self.past())
        self.assertIn("FAILED", self.run_cli("tick"))
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')

    def test_manual_retry_resets_the_budget(self):
        iid = self.add_instruction()
        self.run_cli("tick")
        self.run_cli("fail", iid, "boom")
        self.run_cli("tick")
        self.run_cli("retry", iid)
        self.assertIn("attempt 1 of 1", self.run_cli("tick"))

    def test_watchdog_marks_lost_run_interrupted(self):
        iid = self.add_instruction()
        self.run_cli("tick")
        self.sql("UPDATE item_events SET ts='2020-01-01 00:00:00' WHERE item_id=?", iid)
        out = self.run_cli("tick")
        self.assertIn("FAILED", out)
        self.assertIn("no result reported", out)
        self.assertEqual(len(self.run_cli("log", "--failed").splitlines()), 1)

    def test_recent_unfinished_run_is_left_alone(self):
        iid = self.add_instruction()
        self.run_cli("tick")
        self.run_cli("start", iid)
        self.assertEqual(self.run_cli("tick"), '{"wakeAgent": false}')


class MigrationTests(OnTrackCase):
    def test_v2_database_migrates_and_keeps_rows(self):
        os.makedirs(os.path.dirname(self.db_path))
        c = sqlite3.connect(self.db_path)
        c.executescript("""
            CREATE TABLE items (id TEXT PRIMARY KEY, collection TEXT NOT NULL, title TEXT NOT NULL,
              detail TEXT NOT NULL DEFAULT '', type TEXT NOT NULL DEFAULT 'reminder', message TEXT NOT NULL DEFAULT '',
              due_date TEXT NOT NULL, remind_at TEXT, reminded INTEGER NOT NULL DEFAULT 0,
              followup INTEGER NOT NULL DEFAULT 0, question TEXT NOT NULL DEFAULT 'Did you get to it?',
              ask_at TEXT, cron_job_id TEXT,
              status TEXT NOT NULL DEFAULT 'upcoming' CHECK (status IN ('upcoming','asked','done','open')),
              added TEXT, updated TEXT);
            INSERT INTO items (id, collection, title, due_date) VALUES ('x', 'fights', 'Old fight', '2027-01-01');
            PRAGMA user_version=2;
        """)
        c.commit(); c.close()
        self.assertIn("Old fight", self.run_cli("list"))
        self.assertEqual(self.sql("PRAGMA user_version")[0][0], 6)
        self.assertEqual(self.sql("SELECT retry_max FROM items")[0][0], 2)


class SafetyTests(OnTrackCase):
    def test_unknown_id_fails_loudly(self):
        r = subprocess.run([sys.executable, "-I", SCRIPT, "set", "nope", "done"], capture_output=True, text=True,
                           env={**os.environ, "HERMES_HOME": self.home.name})
        self.assertNotEqual(r.returncode, 0)

    def test_duplicate_add_is_rejected(self):
        args = ["add", "misc", "2999-01-01", "Same"]
        self.run_cli(*args)
        r = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, text=True,
                           env={**os.environ, "HERMES_HOME": self.home.name})
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
