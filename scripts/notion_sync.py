#!/usr/bin/env python3
"""Two-way sync between OnTrack and a Notion database. Only the Status column is editable from Notion.

Config comes from the environment, never from the repo:
  NOTION_TOKEN_FILE   file holding the integration token
  NOTION_DB_ID        target database id
  NOTION_STATE_FILE   JSON file remembering what was pushed (default: next to the token file)
  HERMES_HOME, ONTRACK_TZ  as for ontrack.py

Items are matched by the "OnTrack ID" property. Each run pulls the board, then pushes.
- Notion status edit, OnTrack unchanged (not started, parked, review, done, archived, other): applied through the OnTrack CLI (`set --via notion`).
- OnTrack change, Notion unchanged: pushed.
- Both changed to different values: the item becomes `conflict`. Two pages appear, "[ours: X]" and
  "[notion: Y]". Delete the one to discard, or run `ontrack.py resolve ID ours|theirs`.
- A card created in Notion with no OnTrack ID is adopted: OnTrack creates the item (collection defaults to "notion",
  due date to today, no reminder unless "Remind at" is set), writes the ID back, and tracks it from then on.
- Instructions are managed by BMO: Notion edits to them are ignored and overwritten.
- Statuses the system owns (in-progress, failed, conflict) are ignored when set by hand in Notion.
Prints one summary line. Exit 0 ok, 1 on API errors.
"""
import fcntl, hashlib, json, os, sqlite3, subprocess, sys, tempfile, time, urllib.error, urllib.request

ACCEPT_FROM_NOTION = {"not started": "upcoming", "parked": "open", "review": "review", "done": "done", "archived": "archived", "other": "other"}
THEIRS = "#notion"
STATUS = {"upcoming": "not started", "asked": "in-progress", "open": "parked", "review": "review",
          "failed": "failed", "archived": "archived", "conflict": "conflict", "done": "done", "other": "other"}
API = "https://api.notion.com/v1/"


class Stale(RuntimeError):
    """OnTrack's status changed between the sync reading it and applying a Notion edit."""


class Persist(dict):
    """The new state. Every assignment is saved at once, so a crash loses at most the item in flight."""
    def __init__(self, old, save):
        super().__init__()
        self.old, self.save = old, save

    def __setitem__(self, k, v):
        super().__setitem__(k, v)
        if self.save:
            self.save({**self.old, **self})


def write_state(path, state):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".state-")
    with os.fdopen(fd, "w") as f:
        json.dump(state, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class Lock:
    """Exclusive lock shared with tick.sh, so the two jobs never run at the same time."""
    def __init__(self, path, wait=60):
        self.path, self.wait, self.f = path, wait, None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.f = open(self.path, "w")
        end = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() >= end:
                    self.f.close()
                    raise TimeoutError(f"another OnTrack job held {self.path} for {self.wait}s")
                time.sleep(0.2)

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


class Notion:
    def __init__(self, token):
        self.token = token

    def call(self, method, path, body=None):
        req = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + self.token, "Notion-Version": "2022-06-28",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Notion {e.code} on {method} {path}: {e.read().decode()[:200]}") from None


def text(s):
    return [{"type": "text", "text": {"content": s[:2000]}}] if s else []


def properties(row, tz, status=None, name=None, oid=None):
    p = {
        "Name": {"title": text(name or row["title"])},
        "Collection": {"select": {"name": row["collection"]}},
        "Type": {"select": {"name": row["type"]}},
        "Status": {"status": {"name": status or STATUS[row["status"]]}},
        "Due": {"date": {"start": row["due_date"]}},
        "Summary": {"rich_text": text(row["detail"])},
        "Tags": {"multi_select": [{"name": t} for t in row["tags"].split(",") if t]},
        "OnTrack ID": {"rich_text": text(oid or row["id"])},
        "Remind at": {"date": None},
    }
    if row["remind_at"]:
        p["Remind at"] = {"date": {"start": row["remind_at"].replace(" ", "T"), "time_zone": tz}}
    return p


def digest(props):
    return hashlib.sha256(json.dumps(props, sort_keys=True).encode()).hexdigest()


def plain(prop, kind):
    return "".join(x.get("plain_text", "") for x in (prop or {}).get(kind) or [])


def fetch_pages(api, db_id):
    """({OnTrack ID: {"page_id", "status"}}, [cards with no OnTrack ID]) for every live page."""
    pages, unlinked, cur = {}, [], None
    while True:
        d = api.call("POST", f"databases/{db_id}/query", {"page_size": 100, **({"start_cursor": cur} if cur else {})})
        for r in d["results"]:
            if r.get("archived"):
                continue
            pr = r["properties"]
            st = (pr.get("Status", {}).get("status") or {}).get("name")
            oid = plain(pr.get("OnTrack ID"), "rich_text")
            if oid:
                pages[oid] = {"page_id": r["id"], "status": st}
            elif plain(pr.get("Name"), "title").strip():
                unlinked.append({"page_id": r["id"], "status": st, "title": plain(pr.get("Name"), "title").strip(),
                                 "due": ((pr.get("Due") or {}).get("date") or {}).get("start"),
                                 "remind_at": ((pr.get("Remind at") or {}).get("date") or {}).get("start"),
                                 "collection": ((pr.get("Collection") or {}).get("select") or {}).get("name"),
                                 "detail": plain(pr.get("Summary"), "rich_text")})
        if not d.get("has_more"):
            return pages, unlinked
        cur = d["next_cursor"]


def sync(api, db_id, rows, tz, state, ops, save=None):
    """Pull, reconcile, push. Returns (counts, new_state). `ops` is the OnTrack side (see CliOps)."""
    pages, unlinked = fetch_pages(api, db_id)
    n = dict(created=0, updated=0, unchanged=0, applied=0, ignored=0, conflicts=0, resolved=0, adopted=0)
    rows = list(rows)
    for u in unlinked:  # cards made in Notion become OnTrack items; the loop below writes the ID back
        row = ops.add_item(u)
        rows.append(row)
        pages[row["id"]] = {"page_id": u["page_id"], "status": u["status"]}
        n["adopted"] += 1
    new_state = Persist(state, save)

    def push(row, page, status=None):
        props = properties(row, tz, status)
        if page:
            api.call("PATCH", f"pages/{page['page_id']}", {"properties": props})
            n["updated"] += 1
        else:
            api.call("POST", "pages", {"parent": {"database_id": db_id}, "properties": props})
            n["created"] += 1
        new_state[row["id"]] = {"digest": digest(props), "status": props["Status"]["status"]["name"]}

    def open_conflict(row, page, ours_s, their_s):
        iid = row["id"]
        ops.mark_conflict(iid, ours_s, their_s)
        row = {**row, "status": "conflict"}
        ours_p = properties(row, tz, "conflict", f"[ours: {ours_s}] {row['title']}")
        their_p = properties(row, tz, "conflict", f"[notion: {their_s}] {row['title']}", iid + THEIRS)
        api.call("PATCH", f"pages/{page['page_id']}", {"properties": ours_p})
        api.call("POST", "pages", {"parent": {"database_id": db_id}, "properties": their_p})
        new_state[iid] = {"digest": "", "status": "conflict", "conflict": True}
        n["conflicts"] += 1

    for row in rows:
        iid, page, theirs = row["id"], pages.get(row["id"]), pages.get(row["id"] + THEIRS)
        L = STATUS[row["status"]]
        b = state.get(iid)
        if isinstance(b, str):  # older state format: assume Notion matched OnTrack when it was written
            b = {"digest": b, "status": L}

        if row["status"] == "conflict":
            if not (b or {}).get("conflict"):  # open the two-page conflict view
                ours, their = ops.conflict_sides(iid)
                ours_p = properties(row, tz, "conflict", f"[ours: {ours}] {row['title']}")
                their_p = properties(row, tz, "conflict", f"[notion: {their}] {row['title']}", iid + THEIRS)
                if page:
                    api.call("PATCH", f"pages/{page['page_id']}", {"properties": ours_p})
                else:
                    api.call("POST", "pages", {"parent": {"database_id": db_id}, "properties": ours_p})
                if not theirs:
                    api.call("POST", "pages", {"parent": {"database_id": db_id}, "properties": their_p})
                new_state[iid] = {"digest": "", "status": "conflict", "conflict": True}
                n["conflicts"] += 1
            else:
                keep = "ours" if (not page and not theirs) else "theirs" if (not page) else "ours" if (not theirs) else None
                new_state[iid] = b
                if keep:
                    row = {**row, "status": ops.resolve(iid, keep)}
                    if theirs:
                        api.call("PATCH", f"pages/{theirs['page_id']}", {"archived": True})
                    push(row, page)
                    n["resolved"] += 1
            continue

        if theirs:  # leftover conflict page after a resolve done outside Notion
            api.call("PATCH", f"pages/{theirs['page_id']}", {"archived": True})

        props = properties(row, tz)
        h = digest(props)
        if not page:
            push(row, None)
            continue
        R = page["status"]
        remote_changed = b is not None and R != b["status"]
        local_changed = b is not None and L != b["status"]
        if not remote_changed:
            if b is None or b["digest"] != h or R != L:
                push(row, page)
            else:
                new_state[iid] = b
                n["unchanged"] += 1
            continue
        target = ACCEPT_FROM_NOTION.get(R)
        if R == L:  # both moved to the same place
            new_state[iid] = {"digest": h, "status": L}
            n["unchanged"] += 1
        elif row["type"] == "instruction" or target is None:
            ops.note_ignored(iid, f"notion status {b['status']} -> {R} ignored")
            new_state[iid] = {"digest": "", "status": R}  # the edit is consumed; a crash before the push must not log it twice
            n["ignored"] += 1
            push(row, page)
        elif not local_changed:
            try:
                new_local = ops.apply(iid, target, expect=row["status"])
            except Stale:  # OnTrack moved since we read it: that is a conflict, not a safe overwrite
                open_conflict(row, page, ops.current(iid), target)
                continue
            new_state[iid] = {"digest": "", "status": R}  # the edit is consumed; a crash before the push must not apply it twice
            n["applied"] += 1
            row = {**row, "status": new_local}
            push(row, page)
        else:  # both changed, to different places
            open_conflict(row, page, row["status"], target)
    return n, new_state


class CliOps:
    """The OnTrack side: every change goes through the OnTrack CLI so the event log stays honest."""

    def __init__(self, cli, db_path, env):
        self.cli, self.db_path, self.env = cli, db_path, env

    def run(self, *args):
        r = subprocess.run([sys.executable, "-I", self.cli, *args], capture_output=True, text=True, env=self.env)
        if r.returncode:
            raise RuntimeError(f"ontrack {' '.join(args[:2])} failed: {r.stderr.strip()[:200]}")
        return r.stdout

    def status(self, iid):
        c = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            return c.execute("select status from items where id=?", (iid,)).fetchone()[0]
        finally:
            c.close()

    def apply(self, iid, status, expect=None):
        try:
            self.run("set", iid, status, "--via", "notion", *(["--expect", expect] if expect else []))
        except RuntimeError as e:
            if "left unchanged" in str(e):
                raise Stale(str(e)) from None
            raise
        return self.status(iid)

    def current(self, iid):
        return self.status(iid)

    def mark_conflict(self, iid, ours, theirs):
        self.run("conflict", iid, ours, theirs)

    def add_item(self, u):
        """Create an OnTrack item from a Notion card and return its row."""
        from datetime import datetime
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(self.env.get("ONTRACK_TZ", "UTC"))
        due = (u["due"] or datetime.now(tz).strftime("%Y-%m-%d"))[:10]
        args = ["add", u["collection"] or "notion", due, u["title"], "--detail", u["detail"]]
        if u["remind_at"]:
            t = datetime.fromisoformat(u["remind_at"].replace("Z", "+00:00"))
            if t.tzinfo:
                t = t.astimezone(tz)
            args += ["--remind-at", t.strftime("%Y-%m-%d %H:%M") if len(u["remind_at"]) > 10 else f"{t:%Y-%m-%d} 09:00"]
        else:
            args += ["--no-remind"]
        try:
            out = self.run(*args)
        except RuntimeError as e:
            if "already exists" not in str(e):
                raise
            args[3] = u["title"] + " (notion)"
            out = self.run(*args)
        iid = out.split()[1]
        wanted = ACCEPT_FROM_NOTION.get(u["status"])
        if wanted and wanted != "upcoming":
            self.run("set", iid, wanted, "--via", "notion")
        c = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        c.row_factory = sqlite3.Row
        try:
            return dict(c.execute("select * from items where id=?", (iid,)).fetchone())
        finally:
            c.close()

    def conflict_sides(self, iid):
        c = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            row = c.execute("select detail from item_events where item_id=? and event='conflict' order by id desc limit 1", (iid,)).fetchone()
        finally:
            c.close()
        sides = dict(kv.split("=", 1) for kv in (row[0] if row else "").split())
        return sides.get("ours", "?"), sides.get("theirs", "?")

    def resolve(self, iid, keep):
        self.run("resolve", iid, keep, "--via", "notion")
        return self.status(iid)

    def note_ignored(self, iid, detail):
        self.run("event", iid, "notion_edit_ignored", detail)


def main():
    token_file = os.path.expanduser(os.environ["NOTION_TOKEN_FILE"])
    token = open(token_file).read().strip()
    state_file = os.environ.get("NOTION_STATE_FILE") or os.path.join(os.path.dirname(token_file), "notion-state.json")
    try:
        state = json.load(open(state_file))
    except (OSError, ValueError):
        state = {}
    home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    db_path = f"{home}/home/data/ontrack.db"
    cli = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "ontrack.py")
    ops = CliOps(cli, db_path, {**os.environ, "HERMES_HOME": home})
    try:
        with Lock(os.path.join(os.path.dirname(db_path), "ontrack.lock"), int(os.environ.get("ONTRACK_LOCK_WAIT", "60"))):
            if not os.path.exists(db_path):
                ops.run("list")  # first run: let OnTrack create its database
            db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            rows = [dict(r) for r in db.execute("select * from items order by due_date, id")]
            db.close()
            n, new_state = sync(Notion(token), os.environ["NOTION_DB_ID"], rows, os.environ.get("ONTRACK_TZ", "UTC"), state, ops,
                                save=lambda st: write_state(state_file, st))
    except TimeoutError as e:  # the other job is still running; skip this round quietly
        print('{"wakeAgent": false}' if os.environ.get("NOTION_CRON") else f"notion sync skipped: {e}")
        return 0
    except RuntimeError as e:
        print(f"notion sync failed: {e}", file=sys.stderr)
        return 1
    write_state(state_file, dict(new_state))
    attention = n["conflicts"] or n["ignored"] or n["applied"] or n["resolved"] or n["adopted"]
    if os.environ.get("NOTION_CRON"):  # silent unless the agent should tell the user something
        print(f"NOTION SYNC: {n['adopted']} new card(s) adopted into OnTrack, {n['applied']} edit(s) applied, {n['conflicts']} conflict(s), {n['resolved']} resolved, "
              f"{n['ignored']} ignored. Tell the user briefly; for conflicts say which items and how to resolve."
              if attention else '{"wakeAgent": false}')
    else:
        print("notion sync: " + ", ".join(f"{v} {k}" for k, v in n.items() if v))
    return 0


if __name__ == "__main__":
    sys.exit(main())
