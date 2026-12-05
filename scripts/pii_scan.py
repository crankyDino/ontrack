#!/usr/bin/env python3
"""Fail if a banned term appears in the repo. Terms come from outside the repo.

Terms: one per line (blank lines and #comments ignored), read from the PII_TERMS environment
variable or, if unset, from the file named by PII_TERMS_FILE. Matching is case-insensitive on whole words.

  pii_scan.py --staged    lines added to the index, plus the commit author (pre-commit hook)
  pii_scan.py --tree      every tracked file at HEAD
  pii_scan.py --history   every commit: file contents, messages, author names and emails (CI)

Exit 0 clean, 1 hit, 2 no terms configured (fails closed). Hits print file and line number, never the term.
"""
import os, re, subprocess, sys


def git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True, errors="replace", check=True).stdout


def load_terms():
    raw = os.environ.get("PII_TERMS")
    if raw is None and os.environ.get("PII_TERMS_FILE"):
        try:
            raw = open(os.path.expanduser(os.environ["PII_TERMS_FILE"])).read()
        except OSError:
            raw = None
    terms = [t.strip() for t in (raw or "").splitlines() if t.strip() and not t.lstrip().startswith("#")]
    return re.compile(r"\b(?:" + "|".join(re.escape(t) for t in terms) + r")\b", re.I) if terms else None


def scan_text(rx, label, text, hits):
    for n, line in enumerate(text.splitlines(), 1):
        if rx.search(line):
            hits.append(f"{label}:{n}")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "--tree"
    rx = load_terms()
    if rx is None:
        print("pii_scan: no terms configured (set PII_TERMS or PII_TERMS_FILE); refusing to pass", file=sys.stderr)
        return 2
    hits = []
    if mode == "--staged":
        for line in git("diff", "--cached", "-U0", "--no-color").splitlines():
            if line.startswith("+") and not line.startswith("+++") and rx.search(line):
                hits.append("staged diff")
        ident = git("var", "GIT_AUTHOR_IDENT") + git("var", "GIT_COMMITTER_IDENT")
        scan_text(rx, "git identity", ident, hits)
    elif mode == "--tree":
        for path in git("ls-files", "-z").split("\0"):
            if path:
                scan_text(rx, path, git("show", f"HEAD:{path}"), hits)
    elif mode == "--history":
        for sha in git("rev-list", "--all").split():
            scan_text(rx, f"{sha[:8]} message/author", git("log", "-1", "--format=%an%n%ae%n%cn%n%ce%n%B", sha), hits)
            for path in git("ls-tree", "-r", "--name-only", "-z", sha).split("\0"):
                if path:
                    scan_text(rx, f"{sha[:8]}:{path}", git("show", f"{sha}:{path}"), hits)
    else:
        print(__doc__); return 2
    hits = sorted(set(hits))
    for h in hits:
        print(f"PII term found: {h}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
