# Operations guide

All commands assume `export HERMES_HOME=<your Hermes home>` and `export ONTRACK_TZ=<IANA zone>` and are run from the repo root.

## Where things live

- Code: `~/source/ontrack`. The live scripts `$HERMES_HOME/scripts/ontrack.py` and `$HERMES_HOME/scripts/ontrack-tick.sh` are thin wrapper files that call into this repo, so the checked-out branch is what runs. They are real files because the Hermes cron scheduler rejects symlinks that point outside the scripts directory.
- Database: `$HERMES_HOME/home/data/ontrack.db`.
- Backups of older schema versions: `$HERMES_HOME/home/data/old/`.
- Cron job: `OnTrack tick (every 15 min)`. Check it with the Hermes cron list.

## Everyday commands

```bash
python3 -I src/ontrack.py list --status upcoming
python3 -I src/ontrack.py list --collection fights --status open
python3 -I src/ontrack.py log --failed
python3 -I src/ontrack.py tick --dry-run     # preview what is due, changes nothing
```

## Back up the database

```bash
python3 -I -c "import sqlite3; s=sqlite3.connect('$HERMES_HOME/home/data/ontrack.db'); s.backup(sqlite3.connect('$HERMES_HOME/home/data/old/ontrack.backup.db'))"
```

## Before changing the code

1. Run the tests: `python3 -m unittest discover -s tests`.
2. Work on the `bmo` branch and open a pull request into `master`.
3. A schema change needs a migration in `conn()` and a bump of `PRAGMA user_version`. Back up the database first and add a migration test.

## Troubleshooting

- **Reminder did not arrive:** run `tick --dry-run` to see whether it is due, then `log ID` to see what happened. Check that the Hermes gateway service is running, because it also runs the cron scheduler.
- **Instruction stuck as upcoming:** the watchdog marks it interrupted 30 minutes after it fired. Use `log ID` to see the last event.
- **Wrong time:** all times use `ONTRACK_TZ`; the server clock may be UTC.
