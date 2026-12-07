# ontrack

OnTrack is a small personal tracker that BMO (the Hermes agent) uses for reminders, instructions and watch lists. It stores everything in one SQLite file and keeps a log of what happened to each item.

**Status:** active, in daily use.

## What it does

- Tracks any kind of item in one table: fights, to-dos, watch and reading lists, and more. The `collection` column says which.
- Sends reminders at a set date and time (timezone set by `ONTRACK_TZ`, default UTC). A reminder is not finished by delivery: it follows up until the user answers.
- Asks follow-up questions: by default 2 asks, 24 hours apart (cap 3), only between 08:00 and 20:00. An item nobody answers is archived.
- Runs instructions: static text that BMO reads and carries out when it comes due. An instruction can finish as `review` when the user must check the result.
- Retries failed instructions after a delay, or asks the user when the delay is 0.
- Detects runs that started and never finished, and treats them as failures.
- Holds list entries (watch list, reading list) in status `other`, with no lifecycle.
- Syncs both ways with a Notion board: the user moves cards to change status, and cards made in Notion are adopted into OnTrack. Divergent edits become a `conflict` the user resolves.
- Logs every step in `item_events`, so you can see what happened and when.

## How it runs

Two Hermes cron jobs run every 15 minutes, offset so they do not write at once:

- **Tick:** `scripts/tick.sh` prints the items that are due, or `{"wakeAgent": false}` when nothing is due. The false value tells Hermes not to start the model, so quiet ticks cost no tokens. When something is due, BMO reads the output and acts on it.
- **Notion sync:** `scripts/notion_sync.py` pulls edits from the Notion board, applies them through the CLI, then pushes changes. It is silent unless there is something to tell the user.

## Quick start

The CLI is a single Python file with no dependencies beyond the standard library (Python 3.10 or later, SQLite 3.35 or later). Set `ONTRACK_TZ` to your IANA zone.

```bash
export HERMES_HOME=~/.hermes          # the database lives at $HERMES_HOME/home/data/ontrack.db
python3 -I src/ontrack.py add fights 2027-02-13 "Title of the fight" --ask "Did you watch it?"
python3 -I src/ontrack.py add watch-list 2027-01-01 "A film" --status other --no-remind --no-followup
python3 -I src/ontrack.py list
python3 -I src/ontrack.py tick --dry-run
```

Run `python3 -I src/ontrack.py --help` for the full command list. The module docstring in `src/ontrack.py` is the command reference.

## Layout

```
src/ontrack.py            the CLI and all logic
scripts/tick.sh           cron entry point for the tick
scripts/notion_sync.py    two-way Notion sync
scripts/pii_scan.py       personal-data scan (CI and pre-commit)
scripts/install-hooks.sh  installs the pre-commit hook
.github/workflows/        CI: tests and personal-data scan
tests/              behavior tests (stdlib unittest, throwaway databases)
docs/architecture/  how it works
docs/adr/           decisions and why
docs/guides/        operating it
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Tests run the real script against a temporary `HERMES_HOME`. They never touch the live database.

## Documentation

- [Architecture overview](docs/architecture/overview.md)
- [ADR 0001: SQLite instead of Postgres](docs/adr/0001-sqlite-instead-of-postgres.md)
- [ADR 0002: event log, retries and watchdog](docs/adr/0002-event-log-retries-watchdog.md)
- [ADR 0003: Notion as a two-way board](docs/adr/0003-notion-two-way-board.md)
- [ADR 0004: repeat asks, quiet hours and archiving](docs/adr/0004-repeat-asks-and-archiving.md)
- [Operations guide](docs/guides/operations.md)

## Git workflow

`master` is the reviewed branch. Work happens on `bmo` and goes to `master` through pull requests. Commit messages carry no attributions. CI runs the tests and a scan for personal data on every push to `bmo` and every pull request into `master`. No personal data goes into this repo.
