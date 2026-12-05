"""Behavior tests for scripts/pii_scan.py against throwaway git repos."""
import os, subprocess, sys, tempfile, unittest

SCAN = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts", "pii_scan.py"))


class PiiScanCase(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.git("init", "-q"); self.git("config", "user.name", "Bot"); self.git("config", "user.email", "bot@example.test")

    def tearDown(self):
        self.d.cleanup()

    def git(self, *a):
        subprocess.run(["git", *a], cwd=self.d.name, check=True, capture_output=True)

    def commit(self, name, text, msg="c"):
        with open(os.path.join(self.d.name, name), "w") as f:
            f.write(text)
        self.git("add", "-A"); self.git("commit", "-q", "-m", msg)

    def scan(self, mode, terms="zorblax\nplugh"):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PII_")}
        if terms is not None:
            env["PII_TERMS"] = terms
        return subprocess.run([sys.executable, "-I", SCAN, mode], cwd=self.d.name, env=env, capture_output=True, text=True)

    def test_clean_tree_passes(self):
        self.commit("a.txt", "hello\n")
        self.assertEqual(self.scan("--tree").returncode, 0)

    def test_term_in_tree_fails_and_is_not_echoed(self):
        self.commit("a.txt", "ok\nI am Zorblax\n")
        r = self.scan("--tree")
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.txt:2", r.stdout)
        self.assertNotIn("orblax", r.stdout + r.stderr)

    def test_whole_words_only(self):
        self.commit("a.txt", "zorblaxes\n")
        self.assertEqual(self.scan("--tree").returncode, 0)

    def test_term_in_old_commit_found_by_history(self):
        self.commit("a.txt", "plugh\n"); self.commit("a.txt", "clean\n")
        self.assertEqual(self.scan("--tree").returncode, 0)
        self.assertEqual(self.scan("--history").returncode, 1)

    def test_term_in_commit_message_found_by_history(self):
        self.commit("a.txt", "x\n", msg="thanks zorblax")
        self.assertEqual(self.scan("--history").returncode, 1)

    def test_staged_checks_only_added_lines(self):
        self.commit("a.txt", "plugh\n")
        with open(os.path.join(self.d.name, "a.txt"), "w") as f:
            f.write("clean\n")
        self.git("add", "-A")
        self.assertEqual(self.scan("--staged").returncode, 0)
        with open(os.path.join(self.d.name, "a.txt"), "a") as f:
            f.write("zorblax\n")
        self.git("add", "-A")
        self.assertEqual(self.scan("--staged").returncode, 1)

    def test_no_terms_fails_closed(self):
        self.commit("a.txt", "x\n")
        self.assertEqual(self.scan("--tree", terms=None).returncode, 2)
        self.assertEqual(self.scan("--tree", terms="# only a comment\n").returncode, 2)


if __name__ == "__main__":
    unittest.main()
