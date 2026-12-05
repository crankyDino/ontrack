# ontrack

OnTrack is a small personal tracker that BMO (the Hermes agent) uses for reminders, instructions and watch lists. It stores everything in one SQLite file and keeps a log of what happened to each item.

**Status:** active, in daily use.

## What it does

- Tracks any kind of item in one table: fights, films, albums, events, to-dos. The `collection` column says which.
- Sends reminders at a set date and time (timezone set by `ONTRACK_TZ`, default UTC).
- Runs instructions: static text that BMO reads and carries out when it comes due.
- Asks one follow-up question after an item's date ("did you watch it?").
- Retries failed instructions after a delay, or asks the user when the delay is 0.
- Detects runs that started and never finished, and treats them as failures.
- Logs every step in `item_events`, so you can see what happened and when.

## How it runs

Hermes cron runs `scripts/tick.sh` every 15 minutes. The script prints the items that are due, or `{"wakeAgent": false}` when nothing is due. The false value tells Hermes not to start the model, so quiet ticks cost no tokens. When something is due, BMO reads the output and acts on it.

## Quick start

The CLI is a single Python file with no dependencies beyond the standard library (Python 3.10 or later, SQLite 3.35 or later).

```bash
export HERMES_HOME=~/.hermes          # the database lives at $HERMES_HOME/home/data/ontrack.db
python3 -I src/ontrack.py add fights 2027-02-13 "Merab vs Johnson" --followup --ask "Did you watch it?"
python3 -I src/ontrack.py list
python3 -I src/ontrack.py tick --dry-run
```

Run `python3 -I src/ontrack.py --help` for the full command list. The module docstring in `src/ontrack.py` is the command reference.

## Layout

```
src/ontrack.py      the CLI and all logic
scripts/tick.sh     cron entry point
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
- [Operations guide](docs/guides/operations.md)

## Git workflow

`master` is the reviewed branch. Work happens on `bmo` and goes to `master` through pull requests. Commit messages carry no attributions.
