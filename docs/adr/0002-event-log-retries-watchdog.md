# ADR 0002: event log, retries and watchdog

**Status:** accepted

## Context

A cron tick can wake BMO to carry out an instruction. BMO can fail, crash, or be cut off by a restart. Before this decision, an instruction was marked sent the moment it fired. A lost run left it stuck as upcoming and nobody heard about it.

## Decision

- Record every step in an append-only `item_events` table.
- BMO calls `start`, then `done` or `fail`, around each instruction.
- Derive retry counts and last errors from the log. Keep only the settings (`retry_delay_min`, `retry_max`) on the item.
- A retry delay of 0 means ask the user instead of retrying. This is the default, because a failed instruction may have partly run, and a blind retry can repeat a side effect.
- On retry attempts, BMO reads the log first and does not repeat work an earlier attempt completed.
- A watchdog treats an instruction with no result after 30 minutes as an interrupted attempt.
- `retry ID` starts a fresh retry budget.

## Consequences

- The history of failures and successes is queryable.
- Interruptions are caught instead of staying silent.
- The 30-minute watchdog is a constant in the code. Tasks that legitimately run longer need a per-item setting.
- The log grows. `prune --days 90` removes old rows.
- Reminders do not use this path. Delivery errors for them are tracked by Hermes.
