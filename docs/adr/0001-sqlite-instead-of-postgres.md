# ADR 0001: SQLite instead of Postgres

**Status:** accepted

## Context

The tracker holds a few hundred rows at most and has one writer at a time. It runs inside an LXC with limited disk and RAM. The user wants to query the data outside the chat.

## Decision

Use one SQLite file in WAL mode.

## Consequences

- No server process, no idle RAM, no extra service to upgrade or back up.
- SQLite ships with Python, so there is nothing to install.
- Backups use `sqlite3 bmo.db ".backup file"` or Python's `Connection.backup`. A plain copy can miss data while WAL is active.
- SQLite has no network access. Querying from a desktop or phone needs a separate read-only layer. That is a separate decision and is not made yet.
- If several tools need to write at once, or the data outgrows one file, revisit this and move to Postgres.
