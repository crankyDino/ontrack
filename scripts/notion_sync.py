#!/usr/bin/env python3
"""One-way sync: OnTrack items -> a Notion database. OnTrack stays the source of truth.

Config comes from the environment, never from the repo:
  NOTION_TOKEN_FILE   file holding the integration token
  NOTION_DB_ID        target database id
  NOTION_STATE_FILE   JSON file remembering what was pushed (default: next to the token file)
  HERMES_HOME, ONTRACK_TZ  as for ontrack.py

Items are matched by the "OnTrack ID" property. Only new or changed items are sent.
Prints one summary line. Exit 0 ok, 1 on API errors.
"""
import hashlib, json, os, sqlite3, sys, urllib.error, urllib.request

STATUS = {"upcoming": "not started", "asked": "in-progress", "open": "parked", "review": "review",
          "failed": "failed", "archived": "archived", "conflict": "conflict", "done": "done"}
API = "https://api.notion.com/v1/"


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


def properties(row, tz):
    p = {
        "Name": {"title": text(row["title"])},
        "Collection": {"select": {"name": row["collection"]}},
        "Type": {"select": {"name": row["type"]}},
        "Status": {"status": {"name": STATUS[row["status"]]}},
        "Due": {"date": {"start": row["due_date"]}},
        "Summary": {"rich_text": text(row["detail"])},
        "OnTrack ID": {"rich_text": text(row["id"])},
        "Remind at": {"date": None},
    }
    if row["remind_at"]:
        p["Remind at"] = {"date": {"start": row["remind_at"].replace(" ", "T"), "time_zone": tz}}
    return p


def digest(props):
    return hashlib.sha256(json.dumps(props, sort_keys=True).encode()).hexdigest()


def existing_pages(api, db_id):
    pages, cur = {}, None
    while True:
        d = api.call("POST", f"databases/{db_id}/query", {"page_size": 100, **({"start_cursor": cur} if cur else {})})
        for r in d["results"]:
            if r.get("archived"):
                continue
            rt = r["properties"].get("OnTrack ID", {}).get("rich_text") or []
            if rt:
                pages[rt[0]["plain_text"]] = r["id"]
        if not d.get("has_more"):
            return pages
        cur = d["next_cursor"]


def sync(api, db_id, rows, tz, state):
    """Returns (created, updated, unchanged, new_state)."""
    pages = None
    created = updated = unchanged = 0
    new_state = {}
    for row in rows:
        props = properties(row, tz)
        h = digest(props)
        new_state[row["id"]] = h
        if state.get(row["id"]) == h:
            unchanged += 1
            continue
        if pages is None:
            pages = existing_pages(api, db_id)
        if row["id"] in pages:
            api.call("PATCH", f"pages/{pages[row['id']]}", {"properties": props})
            updated += 1
        else:
            api.call("POST", "pages", {"parent": {"database_id": db_id}, "properties": props})
            created += 1
    return created, updated, unchanged, new_state


def main():
    token_file = os.path.expanduser(os.environ["NOTION_TOKEN_FILE"])
    token = open(token_file).read().strip()
    state_file = os.environ.get("NOTION_STATE_FILE") or os.path.join(os.path.dirname(token_file), "notion-state.json")
    try:
        state = json.load(open(state_file))
    except (OSError, ValueError):
        state = {}
    home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    db = sqlite3.connect(f"file:{home}/home/data/ontrack.db?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    rows = [dict(r) for r in db.execute("select * from items order by due_date, id")]
    new_state = dict(state)
    try:
        c, u, n, ns = sync(Notion(token), os.environ["NOTION_DB_ID"], rows, os.environ.get("ONTRACK_TZ", "UTC"), state)
    except RuntimeError as e:
        print(f"notion sync failed: {e}", file=sys.stderr)
        return 1
    with open(state_file, "w") as f:
        json.dump(ns, f)
    os.chmod(state_file, 0o600)
    print(f"notion sync: {c} created, {u} updated, {n} unchanged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
