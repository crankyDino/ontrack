"""Behavior tests for scripts/backup.py: round-trip backup, verify, prune, restore."""
import os, sqlite3, subprocess, sys, unittest
sys.path.insert(0, os.path.dirname(__file__))
from test_ontrack import OnTrackCase

BACKUP = os.path.join(os.path.dirname(__file__), "..", "scripts", "backup.py")


class BackupCase(OnTrackCase):
    def backup(self, *args):
        r = subprocess.run([sys.executable, "-I", BACKUP, *args], capture_output=True, text=True,
                           env={**os.environ, "HERMES_HOME": self.home.name})
        return r

    def old_dir(self):
        return os.path.join(self.home.name, "home", "data", "old")

    def backups(self):
        return sorted(f for f in os.listdir(self.old_dir()) if f.endswith(".db"))


class RoundTripTests(BackupCase):
    def test_backup_contains_every_row_and_verifies(self):
        self.run_cli("add", "misc", "2999-01-01", "A")
        self.run_cli("add", "misc", "2999-01-02", "B")
        r = self.backup()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2 items", r.stdout)
        f = self.backups()[0]
        self.assertEqual(self.backup("--verify", os.path.join(self.old_dir(), f)).returncode, 0)

    def test_backup_is_mode_600(self):
        self.run_cli("add", "misc", "2999-01-01", "A")
        self.backup()
        f = os.path.join(self.old_dir(), self.backups()[0])
        self.assertEqual(oct(os.stat(f).st_mode)[-3:], "600")

    def test_backup_with_no_database_does_nothing(self):
        r = self.backup()
        self.assertEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(self.db_path))

    def test_verify_rejects_a_garbage_file(self):
        bogus = os.path.join(self.home.name, "bogus.db")
        open(bogus, "w").write("not a database")
        r = self.backup("--verify", bogus)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("FAILED", r.stdout)

    def test_backup_works_while_wal_is_active(self):
        self.run_cli("add", "misc", "2999-01-01", "A")
        c = sqlite3.connect(self.db_path, timeout=10)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("INSERT INTO items (id, collection, title, due_date, status, added) VALUES ('x','misc','In WAL','2999-01-01','upcoming','2026-01-01')")
        c.commit()
        r = self.backup()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2 items", r.stdout)
        c.close()


class PruneTests(BackupCase):
    def test_old_backups_beyond_the_keep_count_are_removed(self):
        self.run_cli("add", "misc", "2999-01-01", "A")
        for _ in range(5):
            self.backup("--keep", "2")
        self.assertEqual(len(self.backups()), 2)

    def test_keep_zero_removes_everything_after_the_new_backup(self):
        self.run_cli("add", "misc", "2999-01-01", "A")
        self.backup("--keep", "0")
        self.assertEqual(self.backups(), [])


class RestoreTests(BackupCase):
    def test_restore_brings_back_deleted_data(self):
        self.run_cli("add", "misc", "2999-01-01", "A")
        self.backup()
        f = os.path.join(self.old_dir(), self.backups()[0])
        self.run_cli("add", "misc", "2999-01-02", "B")
        self.assertEqual(len(self.sql("SELECT * FROM items")), 2)
        r = self.backup("--restore", f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.sql("SELECT * FROM items")), 1)
        self.assertEqual(self.sql("SELECT title FROM items")[0][0], "A")

    def test_restore_takes_a_safety_copy_of_the_live_database_first(self):
        self.run_cli("add", "misc", "2999-01-01", "A")
        good = self.backup()
        f = os.path.join(self.old_dir(), self.backups()[0])
        self.run_cli("add", "misc", "2999-01-02", "B")
        before = set(self.backups())
        self.backup("--restore", f)
        after = set(self.backups())
        self.assertEqual(len(after - before), 1)

    def test_restore_refuses_a_corrupt_backup(self):
        bogus = os.path.join(self.home.name, "bogus.db")
        open(bogus, "w").write("not a database")
        self.run_cli("add", "misc", "2999-01-01", "A")
        r = self.backup("--restore", bogus)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(self.sql("SELECT * FROM items")), 1)  # untouched


if __name__ == "__main__":
    unittest.main()
