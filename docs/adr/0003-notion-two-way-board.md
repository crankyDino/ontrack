# ADR 0003: Notion as a two-way board

**Status:** accepted

## Context

The user wanted a dashboard they can read on a phone and move items around on. Options considered: a read-only SQLite viewer on the LAN (Datasette), a writable viewer (sqlite-web), and a hosted board (Notion).

## Decision

- Use a Notion database as a view and a place to change status. OnTrack stays the source of truth.
- Use the Notion API directly from a script, not an MCP server. The sync runs unattended every 15 minutes and must be deterministic and free of model calls.
- Only the Status column is editable from Notion. Everything else flows one way and is overwritten.
- Apply Notion edits through the OnTrack CLI, so the event log records them.
- Detect conflicts by comparing values against the last pushed state, not timestamps. A divergent edit freezes the item as `conflict` for the user to settle.
- Instructions stay out of reach of the board. BMO manages them, and the user changes them by telling BMO.
- A card made in Notion is adopted into OnTrack and tracked from there.
- The tick and the sync run at pinned minutes and share a lock file, so they never overlap. A Notion edit is applied only if OnTrack's status is still what the sync read (`set --expect`); otherwise the item becomes a conflict. The sync saves its state after every item and marks an edit consumed before pushing, so a crash cannot apply it twice.

## Consequences

- Edits take up to 15 minutes to land, because Notion webhooks need a public endpoint.
- Status options and groups can only be changed in the Notion UI. The API cannot do it.
- The token and database id live outside the repo.
- Data sits on Notion's servers. Nothing personal goes into the repo.
