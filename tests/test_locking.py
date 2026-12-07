"""The tick takes the same lock as the Notion sync, and set --expect protects against stale changes."""
import fcntl, os, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(__file__))
from test_ontrack import OnTrackCase

TICK = os.path.join(os.path.dirname(__file__), "..", "scripts", "tick.sh")


class TickLockTests(OnTrackCase):
    def tick_sh(self, wait):
        return subprocess.run(["bash", TICK], capture_output=True, text=True,
                              env={**os.environ, "HERMES_HOME": self.home.name, "ONTRACK_LOCK_WAIT": str(wait)})

    def test_tick_runs_when_the_lock_is_free(self):
        r = self.tick_sh(5)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), '{"wakeAgent": false}')

    def test_tick_does_not_run_while_the_sync_holds_the_lock(self):
        os.makedirs(os.path.join(self.home.name, "home", "data"))
        f = open(os.path.join(self.home.name, "home", "data", "ontrack.lock"), "w")
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            r = self.tick_sh(1)
        finally:
            f.close()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")


class ExpectTests(OnTrackCase):
    def item(self):
        self.run_cli("add", "misc", "2999-01-01", "X", "--no-remind")
        return self.sql("SELECT id FROM items")[0][0]

    def run_set(self, *args):
        return subprocess.run([sys.executable, "-I", os.path.join(os.path.dirname(__file__), "..", "src", "ontrack.py"), "set", *args],
                              capture_output=True, text=True, env={**os.environ, "HERMES_HOME": self.home.name})

    def test_matching_expectation_applies_the_change(self):
        iid = self.item()
        self.assertEqual(self.run_set(iid, "done", "--expect", "upcoming").returncode, 0)
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "done")

    def test_stale_expectation_changes_nothing_and_exits_3(self):
        iid = self.item()
        self.run_cli("set", iid, "archived")
        r = self.run_set(iid, "done", "--expect", "upcoming")
        self.assertEqual(r.returncode, 3)
        self.assertIn("left unchanged", r.stderr)
        self.assertEqual(self.sql("SELECT status FROM items")[0][0], "archived")
        self.assertEqual(self.sql("SELECT count(*) FROM item_events WHERE event='status_set' AND detail='done'")[0][0], 0)


if __name__ == "__main__":
    unittest.main()
