# ADR 0004: repeat asks, quiet hours and archiving

**Status:** accepted

## Context

Being reminded of something usually means it needs doing. Marking a reminder `done` on delivery hid the cases the user never acted on, and a single follow-up gave no way to tell "not yet" from "forgot".

## Decision

- Reminders are not finished by delivery. They follow up by default. `--no-followup` is for pure FYI items. Instructions default to no follow-up.
- Each item has `asks` (default 2, hard cap 3) and `ask_every_h` (default 24). Asks go out every `ask_every_h` hours until `asks` have been sent.
- An item whose last ask goes unanswered for `ask_every_h` hours is archived, and BMO says so once.
- Any status change by the user resets the count. Deferring twice (`set ID open`) also archives.
- Asks and archive notices only go out between 08:00 and 20:00 (`ONTRACK_ASK_HOURS`). An explicit `ask-at` is exempt.
- List entries use status `other`. They have no lifecycle and are never asked about or archived.
- A cap of 3 is rejected loudly above that, not clamped, so a typo cannot spam the user.

## Consequences

- An item can take about three days from first ask to archive.
- Existing items were not backfilled with follow-ups. Switching them all on would ask about all of them at once.
- The tick clock can be fixed with `ONTRACK_NOW` for tests only.
