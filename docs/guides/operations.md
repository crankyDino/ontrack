# Operations guide

All commands assume `export HERMES_HOME=<your Hermes home>` and `export ONTRACK_TZ=<IANA zone>` and are run from the repo root.

## Where things live

- Code: `~/source/ontrack`. The live scripts `$HERMES_HOME/scripts/ontrack.py` and `$HERMES_HOME/scripts/ontrack-tick.sh` are thin wrapper files that call into this repo, so the checked-out branch is what runs. They are real files because the Hermes cron scheduler rejects symlinks that point outside the scripts directory.
- Database: `$HERMES_HOME/home/data/ontrack.db`.
- Backups of older schema versions: `$HERMES_HOME/home/data/old/`.
- Cron jobs: `OnTrack tick (every 15 min)` at :01, :16, :31 and :46, and `OnTrack Notion sync (every 15 min)` at :05, :20, :35 and :50. Both schedules are pinned to those minutes. Check them with the Hermes cron list. The sync has its own wrapper in the scripts directory that holds the personal settings.

## Everyday commands

```bash
python3 -I src/ontrack.py list --status upcoming
python3 -I src/ontrack.py list --collection fights --status open
python3 -I src/ontrack.py edit ID --title "New title" --detail "co-main added"
python3 -I src/ontrack.py add misc 2027-01-01 "Important thing" --max-deferrals 0   # never auto-archive on deferral
python3 -I src/ontrack.py list --status conflict
python3 -I src/ontrack.py resolve ID ours      # or theirs
python3 -I src/ontrack.py done ID "result" --review
python3 -I src/ontrack.py log --failed
python3 -I src/ontrack.py tick --dry-run     # preview what is due, changes nothing
```

## Back up and restore the database

```bash
python3 -I scripts/backup.py                      # backup, verify, prune old ones (keeps 7 by default)
python3 -I scripts/backup.py --keep 14             # keep more
python3 -I scripts/backup.py --verify FILE         # check a backup is valid without restoring it
python3 -I scripts/backup.py --restore FILE        # overwrite the live database (takes a safety copy first)
```

Backups land in `$HERMES_HOME/home/data/old/`, are WAL-safe (uses SQLite's own backup API, never `cp`), and are mode 600. A restore refuses a backup that fails verification and leaves the live database untouched.

## Before changing the code

1. Run the tests: `python3 -m unittest discover -s tests`.
2. Work on the `bmo` branch and open a pull request into `master`.
3. A schema change needs a migration in `conn()` and a bump of `PRAGMA user_version`. Back up the database first and add a migration test.

## Personal-data guard

`scripts/pii_scan.py` fails if a banned term appears in the repo. The terms are never stored in the repo.

- **CI:** the `pii-scan` job reads the repository secret `PII_TERMS` (one term per line) and scans every commit. With no secret set it fails, on purpose.
- **Local:** a pre-commit hook runs `pii_scan.py --staged` with `PII_TERMS_FILE` pointing at a private terms file. Install it with `scripts/install-hooks.sh <terms-file>`.
- A hit prints the file and line, never the term.

## Notion sync

`scripts/notion_sync.py` keeps a Notion database in step with OnTrack. It needs `NOTION_TOKEN_FILE`, `NOTION_DB_ID`, `HERMES_HOME` and `ONTRACK_TZ` in the environment, and keeps its state in a JSON file next to the token.

- **Status only:** the Status column is the one thing you can edit in Notion. Everything else flows from OnTrack and is overwritten.
- **Accepted from Notion:** `not started`, `parked`, `review`, `done`, `archived`, `other`. They are applied through the CLI, so the event log records `via notion`.
- **Ignored from Notion:** `in-progress`, `failed` and `conflict` are system-owned. Instruction items are managed by BMO. These edits are logged as `notion_edit_ignored` and overwritten.
- **Conflict:** if you and OnTrack both changed an item to different statuses, it becomes `conflict` and Notion shows two pages, `[ours: X]` and `[notion: Y]`. Delete the one to discard, or run `ontrack.py resolve ID ours|theirs`. The next sync cleans up.
- **New cards:** a card created in Notion with no OnTrack ID is adopted. OnTrack creates the item (collection `notion` unless set, due today unless set, a reminder only if `Remind at` is set) and writes the ID back. From then on OnTrack tracks it.
- **No overlap:** the tick and the sync take the same lock file, `$HERMES_HOME/home/data/ontrack.lock`. The second one waits up to 60 seconds (`ONTRACK_LOCK_WAIT`). A sync that cannot get the lock skips the round and tries again 15 minutes later. A tick that cannot get it exits with an error, which shows as a failed run.
- **Stale reads:** a Notion edit is applied with `set --expect <status>`. If OnTrack changed in the meantime, nothing is overwritten and the item becomes a `conflict` instead.
- **Crashes:** the sync saves its state after every item and records an edit as consumed before pushing, so a crash cannot apply the same edit twice.
- **Cron:** with `NOTION_CRON=1` the script prints `{"wakeAgent": false}` unless there is something to tell the user.

## Troubleshooting

- **Reminder did not arrive:** run `tick --dry-run` to see whether it is due, then `log ID` to see what happened. Check that the Hermes gateway service is running, because it also runs the cron scheduler.
- **Instruction stuck as upcoming:** the watchdog marks it interrupted 30 minutes after it fired. Use `log ID` to see the last event.
- **Item never asked about:** check its status is not `other`, that `followup` is on, and that the tick runs inside the ask window (08:00 to 20:00, `ONTRACK_ASK_HOURS`).
- **Notion edit did not land:** it applies on the next sync, up to 15 minutes. Drags to `in-progress`, `failed`, `conflict` and edits to instructions are ignored by design; `log ID` shows `notion_edit_ignored`.
- **Wrong time:** all times use `ONTRACK_TZ`; the server clock may be UTC.
