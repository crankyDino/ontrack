#!/usr/bin/env python3
"""OnTrack, personal tracker: reminders, instructions and watch/do lists in SQLite, with an event log.
DB: $HERMES_HOME/home/data/ontrack.db (tables: items, item_events). All times use the IANA zone in ONTRACK_TZ (default UTC).

Types:   reminder    static text, sent to the user as-is
         instruction static text BMO must read and carry out when it comes due
Status:  upcoming -> asked (follow-up sent once) -> done | open (parked, not done yet) | archived (no reply after the last ask, or deferred --max-deferrals times, default 2; --max-deferrals 0 disables this for the item)
         review   BMO finished and the user still has to check the result (done ID RESULT --review); `set ID done` approves
         other    a list entry (watch list, reading list) with no lifecycle: never asked, never archived; move it to any status when it matters
         conflict set only by the Notion sync when both sides changed an item; resolved by the user
         instructions can also end as `failed` (retries used up or retry delay 0; the user is asked once)

Commands:
  add COLLECTION DATE TITLE [--type reminder|instruction] [--message TEXT] [--detail D]
        [--at HH:MM] [--remind-at "YYYY-MM-DD HH:MM"] [--no-remind]
        [--status other] [--followup] [--ask Q] [--cron JOB_ID] [--retry-delay MIN] [--retry-max N]
  edit ID [--title T] [--detail D] [--message T] [--type T] [--remind-at DT] [--cron JOB_ID|none] [--retry-delay MIN] [--retry-max N]
  set ID done|open|upcoming|review|archived|other [--via notion] [--expect STATUS]  (the user's answers; logged as status_set)
  conflict ID OURS THEIRS           freeze an item both sides changed (the Notion sync calls this)
  resolve ID ours|theirs [--via X]  settle a conflict by keeping one side
  ask-at ID "YYYY-MM-DD[ HH:MM]"    ask about it once more at that time
  list [--collection C] [--status S] [--tag T]
  tags: add/edit --tags "a,b,c" (free-form, lowercased, de-duped); list --tag exact-match
  tick [--dry-run]                  run every 15 min by cron; prints what is due, marks it sent
  -- instruction lifecycle (BMO calls these around doing the work) --
  start ID                          log that BMO began the instruction
  done ID [RESULT] [--review]       log success, status done (or review when the user must check the result)
  fail ID REASON                    log failure and apply the retry policy
  retry ID                          the user asked for another try: re-fire now, resets the retry budget
  -- history --
  log [ID] [--failed] [--limit N]   show the event log
  prune [--days 90]                 delete events older than N days

Retry policy (instructions): retry_delay_min=0 -> ask the user after a failure. retry_delay_min>0 -> re-fire after
that delay, up to retry_max retries (default 2, so 3 attempts). An instruction that was fired/started but never
reported done/fail within 30 minutes is logged `interrupted` and treated as a failure.
Follow-ups: reminders ask by default (--no-followup for pure FYI), at 18:00 the day after DATE, then again every --ask-every hours (default 24) up to --asks times (default 2, cap 3); unanswered 24h after the last ask, the item is archived. Asks only go out 08:00-20:00. Any `set` resets the count.
--cron marks an item that also has a precision cron job; tick then does not send it (no double ping)
but still tracks its status and follow-up.
"""
import argparse, os, re, sqlite3, sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

DB = os.path.join(os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes")), "home/data/ontrack.db")
TZ = ZoneInfo(os.environ.get("ONTRACK_TZ", "UTC"))
# ONTRACK_NOW ("YYYY-MM-DD HH:MM") fixes the clock and exists for tests only.
nowfull = lambda: (datetime.strptime(os.environ["ONTRACK_NOW"], "%Y-%m-%d %H:%M") if os.environ.get("ONTRACK_NOW")
                   else datetime.now(TZ).replace(tzinfo=None, microsecond=0))
now = lambda: nowfull().replace(second=0)
fmt = lambda d: d.strftime("%Y-%m-%d %H:%M")
WATCHDOG = timedelta(minutes=30)
SCHEMA_VERSION = 8
MAX_ASKS = 3  # hard cap on asks per item, whatever the item says
ASK_START, ASK_END = (int(x) for x in os.environ.get("ONTRACK_ASK_HOURS", "8-20").split("-"))  # asks are only sent in this local-hour window
in_ask_window = lambda d: ASK_START <= d.hour < ASK_END
MAX_DEFERRALS = 2  # default: `set ID open` this many times archives the item. Per-item override: items.max_deferrals, 0 = unlimited

ITEMS = """
CREATE TABLE IF NOT EXISTS {name} (
  id TEXT PRIMARY KEY,
  collection TEXT NOT NULL,
  title TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  type TEXT NOT NULL DEFAULT 'reminder' CHECK (type IN ('reminder','instruction')),
  message TEXT NOT NULL DEFAULT '',
  due_date TEXT NOT NULL,
  remind_at TEXT,
  reminded INTEGER NOT NULL DEFAULT 0,
  followup INTEGER NOT NULL DEFAULT 0,
  question TEXT NOT NULL DEFAULT 'Did you get to it?',
  ask_at TEXT,
  cron_job_id TEXT,
  retry_delay_min INTEGER NOT NULL DEFAULT 0,
  retry_max INTEGER NOT NULL DEFAULT 2,
  asks INTEGER NOT NULL DEFAULT 2,
  ask_every_h INTEGER NOT NULL DEFAULT 24,
  max_deferrals INTEGER,
  tags TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'upcoming' CHECK (status IN ('upcoming','asked','done','open','failed','review','archived','conflict','other')),
  added TEXT, updated TEXT
);
"""
EVENTS = """
CREATE TABLE IF NOT EXISTS item_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  event TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS item_events_item ON item_events(item_id, id);
CREATE INDEX IF NOT EXISTS items_collection ON items(collection, due_date);
"""
# events: reminder_sent fired started succeeded failed interrupted retry_scheduled followup_sent asked_user
#         status_set manual_retry cron_owned archived conflict conflict_resolved notion_edit_ignored card_changed


def conn():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    ver = c.execute("PRAGMA user_version").fetchone()[0]
    has_items = c.execute("SELECT 1 FROM sqlite_master WHERE name='items'").fetchone()
    if has_items and ver < SCHEMA_VERSION:  # always keep a copy of the pre-migration file
        old = os.path.join(os.path.dirname(DB), "old")
        os.makedirs(old, exist_ok=True)
        dest = sqlite3.connect(os.path.join(old, f"ontrack.pre-v{SCHEMA_VERSION}.bak"))
        c.backup(dest); dest.close()
    if has_items and ver < 2:  # v1 -> v2
        c.executescript("""
          ALTER TABLE items ADD COLUMN type TEXT NOT NULL DEFAULT 'reminder' CHECK (type IN ('reminder','instruction'));
          ALTER TABLE items ADD COLUMN message TEXT NOT NULL DEFAULT '';
          ALTER TABLE items ADD COLUMN remind_at TEXT;
          ALTER TABLE items ADD COLUMN ask_at TEXT;
          ALTER TABLE items ADD COLUMN cron_job_id TEXT;
          UPDATE items SET remind_at = remind_on || ' 09:00' WHERE remind_on IS NOT NULL AND reminded = 0;
          UPDATE items SET ask_at = ask_on || ' 09:00' WHERE ask_on IS NOT NULL;
          UPDATE items SET message = title WHERE message = '';
          ALTER TABLE items DROP COLUMN remind_on;
          ALTER TABLE items DROP COLUMN ask_on;
        """)
    if has_items and ver < 3:  # v2 -> v3: new status value and retry columns need a table rebuild
        cols = "id,collection,title,detail,type,message,due_date,remind_at,reminded,followup,question,ask_at,cron_job_id,status,added,updated"
        c.executescript("BEGIN;" + ITEMS.format(name="items_new") +
                        f"INSERT INTO items_new ({cols}) SELECT {cols} FROM items;"
                        "DROP TABLE items; ALTER TABLE items_new RENAME TO items; COMMIT;")
    if has_items and ver == 3:  # v3 -> v4: widen the status CHECK (review, archived, conflict)
        cols = "id,collection,title,detail,type,message,due_date,remind_at,reminded,followup,question,ask_at,cron_job_id,retry_delay_min,retry_max,status,added,updated"
        c.executescript("BEGIN;" + ITEMS.format(name="items_new") +
                        f"INSERT INTO items_new ({cols}) SELECT {cols} FROM items;"
                        "DROP TABLE items; ALTER TABLE items_new RENAME TO items; COMMIT;")
    if has_items and ver < 5:  # v4 -> v5: repeat-ask settings
        have = {r[1] for r in c.execute("PRAGMA table_info(items)")}
        for col, ddl in (("asks", "INTEGER NOT NULL DEFAULT 2"), ("ask_every_h", "INTEGER NOT NULL DEFAULT 24")):
            if col not in have:
                c.execute(f"ALTER TABLE items ADD COLUMN {col} {ddl}")
    if has_items and 4 <= ver < 6:  # v4/v5 -> v6: widen the status CHECK again (other)
        cols = "id,collection,title,detail,type,message,due_date,remind_at,reminded,followup,question,ask_at,cron_job_id,retry_delay_min,retry_max,asks,ask_every_h,status,added,updated"
        c.executescript("BEGIN;" + ITEMS.format(name="items_new") +
                        f"INSERT INTO items_new ({cols}) SELECT {cols} FROM items;"
                        "DROP TABLE items; ALTER TABLE items_new RENAME TO items; COMMIT;")
    if has_items and ver < 7:  # v6 -> v7: per-item deferral limit (NULL = use the default)
        have = {r[1] for r in c.execute("PRAGMA table_info(items)")}
        if "max_deferrals" not in have:
            c.execute("ALTER TABLE items ADD COLUMN max_deferrals INTEGER")
    if has_items and ver < 8:  # v7 -> v8: free-form tags, comma-separated
        have = {r[1] for r in c.execute("PRAGMA table_info(items)")}
        if "tags" not in have:
            c.execute("ALTER TABLE items ADD COLUMN tags TEXT NOT NULL DEFAULT ''")
    c.executescript(ITEMS.format(name="items") + EVENTS)
    c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    return c


def norm_tags(raw):
    """"a, B,,a" -> "a,b" : lowercase, de-duped, sorted, comma-joined, no spaces."""
    return ",".join(sorted({t.strip().lower() for t in (raw or "").split(",") if t.strip()}))


def dt(s, default_time="09:00"):
    s = s.strip()
    if len(s) == 10:
        s += " " + default_time
    return fmt(datetime.strptime(s, "%Y-%m-%d %H:%M"))


def log(db, iid, event, detail=""):
    db.execute("INSERT INTO item_events (item_id, ts, event, detail) VALUES (?,?,?,?)",
               (iid, nowfull().strftime("%Y-%m-%d %H:%M:%S"), event, detail))


def window_start(db, iid):
    """Event id of the latest manual_retry; counting of attempts/retries restarts after it."""
    return db.execute("SELECT COALESCE(MAX(id),0) FROM item_events WHERE item_id=? AND event='manual_retry'", (iid,)).fetchone()[0]


def count_events(db, iid, events):
    q = ",".join("?" * len(events))
    return db.execute(f"SELECT COUNT(*) FROM item_events WHERE item_id=? AND id>? AND event IN ({q})",
                      (iid, window_start(db, iid), *events)).fetchone()[0]


def asks_sent(db, iid):
    """Follow-up asks sent since the user last answered (any status_set, retry or conflict resolution resets it)."""
    reset = db.execute("SELECT COALESCE(MAX(id),0) FROM item_events WHERE item_id=? AND event IN ('status_set','manual_retry','conflict_resolved')", (iid,)).fetchone()[0]
    return db.execute("SELECT COUNT(*), MAX(ts) FROM item_events WHERE item_id=? AND event='followup_sent' AND id>?", (iid, reset)).fetchone()


def apply_failure(db, r, reason, kind):
    """Log a failed/interrupted attempt, then retry later or escalate to the user."""
    today = now().strftime("%Y-%m-%d")
    log(db, r["id"], kind, reason)
    used = count_events(db, r["id"], ["retry_scheduled"])
    if r["retry_delay_min"] > 0 and used < r["retry_max"]:
        when = fmt(now() + timedelta(minutes=r["retry_delay_min"]))
        db.execute("UPDATE items SET status='upcoming', reminded=0, remind_at=?, updated=? WHERE id=?", (when, today, r["id"]))
        log(db, r["id"], "retry_scheduled", f"retry {used + 1} of {r['retry_max']} at {when}")
        return f"{kind}; retry {used + 1} of {r['retry_max']} scheduled for {when}"
    db.execute("UPDATE items SET status='failed', ask_at=?, updated=? WHERE id=?", (fmt(now()), today, r["id"]))
    return f"{kind}; no retries left or retry delay is 0, the user will be asked"


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    t_ = sub.add_parser("tick"); t_.add_argument("--dry-run", action="store_true")
    a = sub.add_parser("add")
    a.add_argument("collection"); a.add_argument("date"); a.add_argument("title")
    a.add_argument("--type", default="reminder", choices=["reminder", "instruction"])
    a.add_argument("--message", default=""); a.add_argument("--detail", default="")
    a.add_argument("--at", default="09:00"); a.add_argument("--remind-at")
    a.add_argument("--no-remind", action="store_true")
    a.add_argument("--followup", action=argparse.BooleanOptionalAction, default=None, help="ask whether it got done (default: on for reminders, off for instructions)")
    a.add_argument("--ask", default="Did you get to it?")
    a.add_argument("--status", default="upcoming", choices=["upcoming", "other"], help="other = a list entry with no lifecycle")
    a.add_argument("--asks", type=int, default=2); a.add_argument("--ask-every", type=int, default=24, help="hours between asks")
    a.add_argument("--max-deferrals", type=int, help=f"set ID open this many times archives the item (default {MAX_DEFERRALS}; 0 = never)")
    a.add_argument("--tags", default="", help="comma-separated, e.g. philosophy,african")
    a.add_argument("--cron"); a.add_argument("--retry-delay", type=int, default=0); a.add_argument("--retry-max", type=int, default=2)
    e = sub.add_parser("edit")
    e.add_argument("id"); e.add_argument("--title"); e.add_argument("--detail"); e.add_argument("--message"); e.add_argument("--type", choices=["reminder", "instruction"])
    e.add_argument("--remind-at"); e.add_argument("--cron")
    e.add_argument("--retry-delay", type=int); e.add_argument("--retry-max", type=int)
    e.add_argument("--asks", type=int); e.add_argument("--ask-every", type=int)
    e.add_argument("--max-deferrals", type=int, help="0 = never archive on deferral")
    e.add_argument("--tags", help="comma-separated; replaces the item's tags")
    s = sub.add_parser("set")
    s.add_argument("id"); s.add_argument("status", choices=["done", "open", "upcoming", "review", "archived", "other"])
    s.add_argument("--via", default=""); s.add_argument("--expect", help="only change the item if its status is still this (exit 3 otherwise)")
    cf = sub.add_parser("conflict"); cf.add_argument("id"); cf.add_argument("ours"); cf.add_argument("theirs")
    rs = sub.add_parser("resolve"); rs.add_argument("id"); rs.add_argument("keep", choices=["ours", "theirs"]); rs.add_argument("--via", default="")
    ev = sub.add_parser("event"); ev.add_argument("id"); ev.add_argument("name", choices=["notion_edit_ignored"]); ev.add_argument("detail", nargs="?", default="")
    k = sub.add_parser("ask-at")
    k.add_argument("id"); k.add_argument("when")
    l = sub.add_parser("list")
    l.add_argument("--collection"); l.add_argument("--status"); l.add_argument("--tag", help="exact tag, matched against the comma-separated list")
    for name in ("start", "retry"):
        sub.add_parser(name).add_argument("id")
    d_ = sub.add_parser("done"); d_.add_argument("id"); d_.add_argument("result", nargs="?", default=""); d_.add_argument("--review", action="store_true")
    f_ = sub.add_parser("fail"); f_.add_argument("id"); f_.add_argument("reason")
    g = sub.add_parser("log")
    g.add_argument("id", nargs="?"); g.add_argument("--failed", action="store_true"); g.add_argument("--limit", type=int, default=30)
    pr = sub.add_parser("prune"); pr.add_argument("--days", type=int, default=90)
    args = p.parse_args()
    db, today = conn(), now().strftime("%Y-%m-%d")

    def item(iid):
        r = db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
        return r or sys.exit(f"no such id: {iid}")

    if args.cmd == "add":
        datetime.strptime(args.date, "%Y-%m-%d")
        remind_at = None if args.no_remind else dt(args.remind_at or f"{args.date} {args.at}")
        iid = re.sub(r"[^a-z0-9]+", "-", f"{args.date}-{args.title}".lower()).strip("-")[:60]
        if not 1 <= args.asks <= MAX_ASKS:
            sys.exit(f"asks must be 1 to {MAX_ASKS}: at most {MAX_ASKS} asks per item")
        if args.ask_every < 1:
            sys.exit("ask-every must be at least 1 hour")
        if args.max_deferrals is not None and args.max_deferrals < 0:
            sys.exit("max-deferrals must be 0 or more")
        followup = (args.type == "reminder") if args.followup is None else args.followup
        msg = args.message or (args.title + (f"\n{args.detail}" if args.detail else ""))
        try:
            db.execute("INSERT INTO items (id,collection,title,detail,type,message,due_date,remind_at,followup,question,cron_job_id,retry_delay_min,retry_max,asks,ask_every_h,max_deferrals,tags,status,added) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (iid, args.collection, args.title, args.detail, args.type, msg, args.date, remind_at,
                        int(followup), args.ask, args.cron, args.retry_delay, args.retry_max, args.asks, args.ask_every, args.max_deferrals, norm_tags(args.tags), args.status, today))
        except sqlite3.IntegrityError:
            sys.exit(f"already exists: {iid}")
        db.commit(); print(f"added {iid}  remind_at={remind_at}  type={args.type}  cron={args.cron}")
    elif args.cmd == "edit":
        item(args.id)
        sets, par = ["updated=?"], [today]
        if args.title:
            cur = item(args.id)
            dup = db.execute("SELECT 1 FROM items WHERE collection=? AND due_date=? AND title=? AND id!=?",
                             (cur["collection"], cur["due_date"], args.title, args.id)).fetchone()
            if dup: sys.exit("an item with this title already exists on this date in this collection")
            sets.append("title=?"); par.append(args.title)
        if args.detail is not None: sets.append("detail=?"); par.append(args.detail)
        if args.message is not None: sets.append("message=?"); par.append(args.message)
        if args.type: sets.append("type=?"); par.append(args.type)
        if args.remind_at: sets += ["remind_at=?", "reminded=0"]; par.append(dt(args.remind_at))
        if args.cron is not None: sets.append("cron_job_id=?"); par.append(None if args.cron == "none" else args.cron)
        if args.retry_delay is not None: sets.append("retry_delay_min=?"); par.append(args.retry_delay)
        if args.retry_max is not None: sets.append("retry_max=?"); par.append(args.retry_max)
        if args.asks is not None:
            if not 1 <= args.asks <= MAX_ASKS: sys.exit(f"asks must be 1 to {MAX_ASKS}: at most {MAX_ASKS} asks per item")
            sets.append("asks=?"); par.append(args.asks)
        if args.ask_every is not None:
            if args.ask_every < 1: sys.exit("ask-every must be at least 1 hour")
            sets.append("ask_every_h=?"); par.append(args.ask_every)
        if args.max_deferrals is not None:
            if args.max_deferrals < 0: sys.exit("max-deferrals must be 0 or more")
            sets.append("max_deferrals=?"); par.append(args.max_deferrals)
        if args.tags is not None:
            sets.append("tags=?"); par.append(norm_tags(args.tags))
        db.execute(f"UPDATE items SET {', '.join(sets)} WHERE id=?", par + [args.id])
        db.commit()
        changed = [f for f in ("title", "detail") if getattr(args, f) is not None]
        if changed:
            log(db, args.id, "card_changed", ", ".join(changed)); db.commit()
        print(f"edited {args.id}")
    elif args.cmd == "set":
        cur = item(args.id)
        if args.expect and cur["status"] != args.expect:
            print(f"{args.id}: status is {cur['status']}, not {args.expect}; left unchanged", file=sys.stderr)
            sys.exit(3)
        status = args.status
        limit = MAX_DEFERRALS
        if status == "open":  # the second deferral archives the item, unless max_deferrals overrides it (0 = never)
            limit = MAX_DEFERRALS if cur["max_deferrals"] is None else cur["max_deferrals"]
            if limit:
                deferrals = db.execute("SELECT COUNT(*) FROM item_events WHERE item_id=? AND event='status_set' AND detail LIKE 'open%'", (args.id,)).fetchone()[0]
                if deferrals + 1 >= limit:
                    status = "archived"
        db.execute("UPDATE items SET status=?, updated=? WHERE id=?", (status, today, args.id))
        log(db, args.id, "status_set", args.status + (f" via {args.via}" if args.via else ""))
        if status != args.status:
            log(db, args.id, "archived", f"deferred {limit} times")
        db.commit(); print(f"{args.id} -> {status}" + (f" (archived: deferred {limit} times)" if status != args.status else ""))
    elif args.cmd == "conflict":
        item(args.id)
        db.execute("UPDATE items SET status='conflict', updated=? WHERE id=?", (today, args.id))
        log(db, args.id, "conflict", f"ours={args.ours} theirs={args.theirs}")
        db.commit(); print(f"{args.id}: conflict (ours={args.ours}, theirs={args.theirs})")
    elif args.cmd == "resolve":
        r = item(args.id)
        if r["status"] != "conflict":
            sys.exit(f"{args.id} is not in conflict")
        last = db.execute("SELECT detail FROM item_events WHERE item_id=? AND event='conflict' ORDER BY id DESC LIMIT 1", (args.id,)).fetchone()
        sides = dict(kv.split("=", 1) for kv in last["detail"].split()) if last else {}
        if args.keep not in sides:
            sys.exit(f"{args.id}: no recorded {args.keep} side")
        db.execute("UPDATE items SET status=?, updated=? WHERE id=?", (sides[args.keep], today, args.id))
        log(db, args.id, "conflict_resolved", f"kept {args.keep} ({sides[args.keep]})" + (f" via {args.via}" if args.via else ""))
        db.commit(); print(f"{args.id} -> {sides[args.keep]} (kept {args.keep})")
    elif args.cmd == "event":
        item(args.id); log(db, args.id, args.name, args.detail); db.commit(); print(f"{args.id}: logged {args.name}")
    elif args.cmd == "ask-at":
        item(args.id)
        db.execute("UPDATE items SET ask_at=?, updated=? WHERE id=?", (dt(args.when), today, args.id))
        db.commit(); print(f"{args.id}: will ask again at {dt(args.when)}")
    elif args.cmd == "start":
        item(args.id); log(db, args.id, "started"); db.commit(); print(f"{args.id}: started")
    elif args.cmd == "done":
        item(args.id)
        status = "review" if args.review else "done"
        db.execute("UPDATE items SET status=?, updated=? WHERE id=?", (status, today, args.id))
        log(db, args.id, "succeeded", args.result); db.commit(); print(f"{args.id}: {status}")
    elif args.cmd == "fail":
        r = item(args.id); out = apply_failure(db, r, args.reason, "failed"); db.commit(); print(f"{args.id}: {out}")
    elif args.cmd == "retry":
        item(args.id)
        db.execute("UPDATE items SET status='upcoming', reminded=0, remind_at=?, ask_at=NULL, updated=? WHERE id=?", (fmt(now()), today, args.id))
        log(db, args.id, "manual_retry", "the user asked for a retry"); db.commit(); print(f"{args.id}: will re-fire on the next tick")
    elif args.cmd == "log":
        q, par = "SELECT * FROM item_events WHERE 1=1", []
        if args.id: q += " AND item_id=?"; par.append(args.id)
        if args.failed: q += " AND event IN ('failed','interrupted')"
        rows = db.execute(q + " ORDER BY id DESC LIMIT ?", par + [args.limit]).fetchall()
        for r in reversed(rows):
            print(f"{r['ts']}  {r['event']:15} {r['item_id']}  {r['detail']}")
    elif args.cmd == "prune":
        cut = (nowfull() - timedelta(days=args.days)).strftime("%Y-%m-%d %H:%M:%S")
        n = db.execute("DELETE FROM item_events WHERE ts<?", (cut,)).rowcount; db.commit(); print(f"pruned {n} events")
    elif args.cmd == "list":
        q, par = "SELECT * FROM items WHERE 1=1", []
        for col, val in (("collection", args.collection), ("status", args.status)):
            if val:
                q += f" AND {col}=?"; par.append(val)
        if args.tag:
            q += " AND (',' || tags || ',') LIKE ?"; par.append(f"%,{args.tag.strip().lower()},%")
        for r in db.execute(q + " ORDER BY due_date", par):
            fails = count_events(db, r["id"], ["failed", "interrupted"]) if r["type"] == "instruction" else 0
            bits = [f"remind {r['remind_at']}" if r["remind_at"] and not r["reminded"] else "",
                    r["type"] if r["type"] != "reminder" else "",
                    f"retry {r['retry_delay_min']}m x{r['retry_max']}, failures {fails}" if r["type"] == "instruction" else "",
                    f"cron:{r['cron_job_id']}" if r["cron_job_id"] else "",
                    f"ask-at {r['ask_at']}" if r["ask_at"] else "",
                    f"tags:{r['tags']}" if r["tags"] else ""]
            extra = "  [" + ", ".join(b for b in bits if b) + "]" if any(bits) else ""
            print(f"{r['due_date']}  {r['collection']:8} {r['status']:8} {r['id']}  {r['title']}{extra}")
    elif args.cmd == "tick":
        n_, out, dry = fmt(now()), [], args.dry_run
        late = lambda when: " (sent late)" if now() - datetime.strptime(when, "%Y-%m-%d %H:%M") > timedelta(minutes=60) else ""
        # 1. watchdog: instructions fired/started but never finished are interrupted attempts
        if not dry:
            for r in db.execute("SELECT * FROM items WHERE type='instruction' AND status='upcoming' AND reminded=1").fetchall():
                last = db.execute("SELECT event, ts FROM item_events WHERE item_id=? ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
                if last and last["event"] in ("fired", "started") and nowfull() - datetime.strptime(last["ts"], "%Y-%m-%d %H:%M:%S") > WATCHDOG:
                    apply_failure(db, r, "no result reported within 30 min (run interrupted or lost)", "interrupted")
        # 2. due reminders and instructions
        for r in db.execute("SELECT * FROM items WHERE status='upcoming' AND reminded=0 AND remind_at IS NOT NULL AND remind_at<=? ORDER BY remind_at", (n_,)).fetchall():
            if r["cron_job_id"]:  # a precision cron job owns delivery
                if not dry: log(db, r["id"], "cron_owned", f"cron {r['cron_job_id']} handles delivery")
            elif r["type"] == "instruction":
                attempt = count_events(db, r["id"], ["fired"]) + 1
                out.append(f"INSTRUCTION {r['id']} (attempt {attempt} of {r['retry_max'] + 1 if r['retry_delay_min'] > 0 else 1}){late(r['remind_at'])}: {r['message'] or r['title']}")
                if not dry: log(db, r["id"], "fired", f"attempt {attempt}")
            else:
                out.append(f"REMINDER {r['id']}{late(r['remind_at'])}: {r['message'] or r['title']}")
                if not dry: log(db, r["id"], "reminder_sent")
            if not dry:
                # a plain reminder with no follow-up is finished once delivered; an instruction stays until `done`/`fail`
                new = "done" if (r["type"] == "reminder" and not r["followup"]) else r["status"]
                db.execute("UPDATE items SET reminded=1, status=?, updated=? WHERE id=?", (new, today, r["id"]))
        # 3. follow-up asks. Automatic asks only go out in the ask window (default 08:00-20:00); an explicit ask-at time is exempt.
        win = in_ask_window(nowfull())
        due_asks = db.execute("SELECT * FROM items WHERE followup=1 AND status='upcoming' AND datetime(due_date, '+1 day', '+18 hours')<=? ORDER BY due_date", (n_,)).fetchall() if win else []
        due_asks += db.execute("SELECT * FROM items WHERE status IN ('asked','open') AND ask_at IS NOT NULL AND ask_at<=? ORDER BY due_date", (n_,)).fetchall()
        for r in due_asks:
            sent, _ = asks_sent(db, r["id"])
            out.append(f"FOLLOWUP {r['id']}: {r['title']}: {r['question']} (ask {sent + 1} of {min(r['asks'], MAX_ASKS)})")
            if not dry:
                db.execute("UPDATE items SET status='asked', ask_at=NULL, updated=? WHERE id=?", (today, r["id"]))
                log(db, r["id"], "followup_sent")
        # 3b. repeat asks while unanswered; once the last ask has sat unanswered for ask_every_h hours the item is archived
        if win:
            for r in db.execute("SELECT * FROM items WHERE status='asked'").fetchall():
                sent, last = asks_sent(db, r["id"])
                if not sent or nowfull() - datetime.strptime(last, "%Y-%m-%d %H:%M:%S") < timedelta(hours=r["ask_every_h"]):
                    continue
                if sent < min(r["asks"], MAX_ASKS):
                    out.append(f"FOLLOWUP {r['id']}: {r['title']}: {r['question']} (ask {sent + 1} of {min(r['asks'], MAX_ASKS)}, no answer yet)")
                    if not dry: log(db, r["id"], "followup_sent")
                else:
                    out.append(f"ARCHIVED {r['id']}: {r['title']}: no reply within {r['ask_every_h']}h of the last ask")
                    if not dry:
                        db.execute("UPDATE items SET status='archived', updated=? WHERE id=?", (today, r["id"]))
                        log(db, r["id"], "archived", f"no reply within {r['ask_every_h']}h of ask {sent}")
        # 4. failed instructions: ask the user once
        for r in db.execute("SELECT * FROM items WHERE status='failed' AND ask_at IS NOT NULL AND ask_at<=?", (n_,)).fetchall():
            tries = count_events(db, r["id"], ["failed", "interrupted"])
            err = db.execute("SELECT detail FROM item_events WHERE item_id=? AND event IN ('failed','interrupted') ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
            out.append(f"FAILED {r['id']}: instruction '{r['title']}' failed {tries} time(s). Last error: {err['detail'] if err else 'unknown'}. Tell the user and ask whether to retry.")
            if not dry:
                db.execute("UPDATE items SET ask_at=NULL WHERE id=?", (r["id"],))
                log(db, r["id"], "asked_user", "asked the user whether to retry")
        db.commit()
        print("\n".join(out) if out else '{"wakeAgent": false}')


main()
