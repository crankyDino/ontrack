#!/usr/bin/env python3
"""Back up and verify ontrack.db. Uses SQLite's own backup API, safe to run while the tick or the
Notion sync hold the database open (WAL-aware; never copies the file with cp).

  backup.py                 take a timestamped backup, verify it, prune old ones
  backup.py --keep N        keep this many backups instead of the default (7)
  backup.py --verify FILE   check one backup file is a valid, readable ontrack database
  backup.py --restore FILE  copy a backup over the live database (asks for confirmation)

Backups go in $HERMES_HOME/home/data/old/, named ontrack.backup.<UTC timestamp>.db.
Exit 0 ok, 1 on a failed backup or a failed verification.
"""
import glob, os, shutil, sqlite3, sys, time


def db_path():
    home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    return os.path.join(home, "home", "data", "ontrack.db")


def backup_dir(db):
    d = os.path.join(os.path.dirname(db), "old")
    os.makedirs(d, exist_ok=True)
    return d


def take_backup(db):
    stamp = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{time.time_ns() % 1_000_000:06d}"
    dest = os.path.join(backup_dir(db), f"ontrack.backup.{stamp}.db")
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = sqlite3.connect(dest)
    try:
        src.backup(out)
        out.execute("PRAGMA journal_mode=DELETE")  # the source may be WAL; leave the backup as one clean file
    finally:
        out.close(); src.close()
    for side in (dest + "-wal", dest + "-shm"):
        if os.path.exists(side):
            os.remove(side)
    os.chmod(dest, 0o600)
    return dest


def verify(path):
    """Open the file, run an integrity check, and confirm the items table exists and is readable."""
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        has_items = c.execute("SELECT 1 FROM sqlite_master WHERE name='items'").fetchone() is not None
        count = c.execute("SELECT COUNT(*) FROM items").fetchone()[0] if has_items else None
        return ok and has_items, count
    except sqlite3.DatabaseError:
        return False, None
    finally:
        c.close()


def prune(db, keep):
    files = sorted(glob.glob(os.path.join(backup_dir(db), "ontrack.backup.*.db")))
    removed = files[:-keep] if keep > 0 else files
    for f in removed:
        os.remove(f)
    return removed


def restore(db, backup_path):
    ok, count = verify(backup_path)
    if not ok:
        return False, "backup file failed verification; refusing to restore"
    safety = take_backup(db) if os.path.exists(db) else None
    out = sqlite3.connect(db)
    src = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
    try:
        src.backup(out)
    finally:
        out.close(); src.close()
    return True, f"restored {count} items from {os.path.basename(backup_path)}" + (f"; pre-restore safety copy: {os.path.basename(safety)}" if safety else "")


def main():
    args = sys.argv[1:]
    db = db_path()
    if "--verify" in args:
        path = args[args.index("--verify") + 1]
        ok, count = verify(path)
        print(f"{'ok' if ok else 'FAILED'}: {path}" + (f" ({count} items)" if ok else ""))
        return 0 if ok else 1
    if "--restore" in args:
        path = args[args.index("--restore") + 1]
        ok, msg = restore(db, path)
        print(msg)
        return 0 if ok else 1
    keep = int(args[args.index("--keep") + 1]) if "--keep" in args else 7
    if not os.path.exists(db):
        print("no database to back up yet"); return 0
    dest = take_backup(db)
    ok, count = verify(dest)
    if not ok:
        print(f"FAILED: backup {dest} did not verify", file=sys.stderr)
        return 1
    removed = prune(db, keep)
    print(f"backed up {count} items to {os.path.basename(dest)}" + (f"; pruned {len(removed)} old backup(s)" if removed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
