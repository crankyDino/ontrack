# Architecture overview

## Components

- **`src/ontrack.py`:** the only code. A command-line tool that reads and writes the database.
- **`scripts/tick.sh`:** the cron entry point. It runs `ontrack.py tick`.
- **`scripts/notion_sync.py`:** the two-way Notion sync. It changes OnTrack only by calling the CLI, so the event log stays complete.
- **`scripts/pii_scan.py`:** fails CI and the pre-commit hook when a banned term appears. The terms live outside the repo.
- **SQLite database:** `$HERMES_HOME/home/data/ontrack.db`, in WAL mode.
- **Hermes cron job `OnTrack tick (every 15 min)`:** runs the script and wakes BMO only when the script prints items.
- **Hermes cron job `OnTrack Notion sync (every 15 min)`:** runs the sync five minutes into each quarter hour and wakes BMO only for applied edits, adopted cards, conflicts or ignored edits.
- **`ontrack` skill:** tells BMO how to use the CLI and how to act on tick output.

## Data model

Table `items`, one row per thing:

- `collection`: what it is (fights, ontrack-todo, watch-list, reading-list, misc).
- `type`: `reminder` (send the text as it is) or `instruction` (BMO carries the text out).
- `message`: the static text.
- `due_date`, `remind_at`: the event date, and the date and time (in `ONTRACK_TZ`) to send the reminder.
- `followup`, `question`, `ask_at`: whether to ask after the due date, what to ask, and an optional extra time to ask. Reminders follow up by default; instructions do not.
- `asks`, `ask_every_h`: how many asks to send (default 2, cap 3) and the hours between them (default 24).
- `cron_job_id`: set when a precision cron job also covers the item. The tick then skips sending it.
- `retry_delay_min`, `retry_max`: retry settings for instructions. A delay of 0 means ask the user.
- `max_deferrals`: overrides the deferral-archive rule for one item. `NULL` uses the default (2). `0` means a deferral (`set ID open`) never archives this item.
- `tags`: free-form, comma-separated, lowercased and de-duped on write (`add/edit --tags "a,b"`). Filter with `list --tag exact-name`. One-way to Notion, as a `Tags` multi_select column; not editable from the board.
- `status`:
  - `upcoming`: nothing has happened yet.
  - `asked`: the one follow-up was sent and the user has not answered.
  - `open`: the user said not yet. Parked, but still intended.
  - `review`: BMO finished its part and the user still has to check the result. `set ID done` approves it.
  - `done`: finished and needs no more looking at.
  - `failed`: an instruction failed and its retries ran out. Only instructions get this.
  - `archived`: no plan to act on it. Set by the user, by the tick when the last ask gets no reply, or when the user defers the item (`set ID open`) a second time.
  - `other`: a list entry (watch list, reading list) with no lifecycle. Never asked, never archived. The user moves it to any status when it matters, by asking or by moving the Notion card.
  - `conflict`: set by the Notion sync when both sides changed the item. The user resolves it.

Table `item_events`, one row per thing that happens to an item: `reminder_sent`, `fired`, `started`, `succeeded`, `failed`, `interrupted`, `retry_scheduled`, `followup_sent`, `asked_user`, `status_set` (with `via notion` when it came from the board), `manual_retry`, `cron_owned`, `archived`, `conflict`, `conflict_resolved`, `notion_edit_ignored`, `card_changed` (title and/or detail edited).

Retry counts and last errors come from this log. They are not stored on the item, so they cannot drift.

## The tick

Each run does these things in order:

1. **Watchdog.** An instruction that was fired or started, and has no result after 30 minutes, is logged as `interrupted` and handled like a failure.
2. **Due items.** Anything with `remind_at` in the past that has not been sent is printed and marked sent. Overdue items are sent with `(sent late)`. A reminder added with `--no-followup` becomes `done`. Any other reminder waits for an answer.
3. **First asks.** Items with `followup` set are asked at 18:00 the day after `due_date`, inside the ask window.
4. **Repeat asks and archiving.** An unanswered `asked` item is asked again every `ask_every_h` hours (default 24) until `asks` asks have gone out (default 2, hard cap 3). Once the last ask has sat unanswered for `ask_every_h` hours the item is archived and reported once. Any `set` resets the count. Asks and the archive notice only go out between 08:00 and 20:00 (`ONTRACK_ASK_HOURS`); an explicit `ask-at` time is exempt.
5. **Failed instructions.** Each is reported once, so BMO can ask the user whether to retry.

If nothing is due, it prints `{"wakeAgent": false}`.

## Instruction lifecycle

```
tick prints INSTRUCTION  ->  BMO: start ID  ->  does the work  ->  done ID  |  done ID --review  |  fail ID
done ID --review: status review, the user checks the result and approves with `set ID done`
fail ID: delay > 0 and retries left  ->  retry_scheduled, tick re-fires after the delay
         delay 0 or no retries left  ->  status failed, next tick prints FAILED, BMO asks the user
retry ID (user said yes)             ->  re-fires on the next tick, retry budget resets
```

## Failure behavior

- **Gateway down:** nothing fires. Items that came due are sent on the first tick after it returns.
- **Run lost mid-task:** the watchdog catches it after 30 minutes.
- **Database upgrades:** `conn()` migrates old databases on the first run and sets `PRAGMA user_version`. The current version is 6, and every migration copies the file to `data/old/ontrack.pre-v<N>.bak` first.

## Notion sync

One Notion database mirrors the items, matched by an `OnTrack ID` property. Each run pulls first, then pushes.

- **Three-way compare.** For each item the sync compares the Notion status, the OnTrack status and the status it last pushed. Timestamps are never used, because the sync's own pushes change them.
- **Notion edit, OnTrack unchanged:** applied through `set --via notion`. Accepted board statuses: `not started`, `parked`, `review`, `done`, `archived`, `other`.
- **OnTrack change, Notion unchanged:** pushed.
- **Both changed to different statuses:** the item becomes `conflict` and Notion shows `[ours: X]` and `[notion: Y]`. The user deletes one page or runs `resolve ID ours|theirs`.
- **Ignored:** drags to `in-progress`, `failed` or `conflict`, and any edit to an instruction. They are logged and overwritten.
- **Adoption:** a card with no `OnTrack ID` becomes an item and gets its ID written back.
- **Safety:** the sync and the tick share one lock file and run at pinned minutes. Edits are applied with `set --expect`, so a status that changed since the sync read it becomes a conflict. State is saved after every item.
- **Board names:** `upcoming` is `not started`, `asked` is `in-progress`, `open` is `parked`. The rest keep their names.
