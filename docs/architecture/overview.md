# Architecture overview

## Components

- **`src/ontrack.py`:** the only code. A command-line tool that reads and writes the database.
- **`scripts/tick.sh`:** the cron entry point. It runs `ontrack.py tick`.
- **SQLite database:** `$HERMES_HOME/home/data/ontrack.db`, in WAL mode.
- **Hermes cron job `OnTrack tick (every 15 min)`:** runs the script and wakes BMO only when the script prints items.
- **`ontrack` skill:** tells BMO how to use the CLI and how to act on tick output.

## Data model

Table `items`, one row per thing:

- `collection`: what it is (fights, movies, albums, misc).
- `type`: `reminder` (send the text as it is) or `instruction` (BMO carries the text out).
- `message`: the static text.
- `due_date`, `remind_at`: the event date, and the date and time (in `ONTRACK_TZ`) to send the reminder.
- `followup`, `question`, `ask_at`: whether to ask once after the due date, what to ask, and an optional extra time to ask again.
- `cron_job_id`: set when a precision cron job also covers the item. The tick then skips sending it.
- `retry_delay_min`, `retry_max`: retry settings for instructions. A delay of 0 means ask the user.
- `status`:
  - `upcoming`: nothing has happened yet.
  - `asked`: the one follow-up was sent and the user has not answered.
  - `open`: the user said not yet. Parked, but still intended.
  - `review`: BMO finished its part and the user still has to check the result. `set ID done` approves it.
  - `done`: finished and needs no more looking at.
  - `failed`: an instruction failed and its retries ran out. Only instructions get this.
  - `archived`: no plan to act on it. Set by the user, by the tick when a follow-up gets no reply within 24 hours, or when the user defers the item (`set ID open`) a second time.
  - `other`: a list entry (watch list, reading list) with no lifecycle. Never asked, never archived. The user moves it to any status when it matters, by asking or by moving the Notion card.
  - `conflict`: set by the Notion sync when both sides changed the item. The user resolves it.

Table `item_events`, one row per thing that happens to an item: `reminder_sent`, `fired`, `started`, `succeeded`, `failed`, `interrupted`, `retry_scheduled`, `followup_sent`, `asked_user`, `status_set`, `manual_retry`, `cron_owned`.

Retry counts and last errors come from this log. They are not stored on the item, so they cannot drift.

## The tick

Each run does four things in order:

1. **Watchdog.** An instruction that was fired or started, and has no result after 30 minutes, is logged as `interrupted` and handled like a failure.
2. **Due items.** Anything with `remind_at` in the past that has not been sent is printed and marked sent. Overdue items are sent with `(sent late)`. A plain reminder with no follow-up becomes `done`.
3. **Follow-ups.** Items with `followup` set are asked about once at 18:00 the day after `due_date`.
4. **Failed instructions.** Each is reported once, so BMO can ask the user whether to retry.
5. **Repeat asks and archiving.** An unanswered `asked` item is asked again every `ask_every_h` hours (default 24) until `asks` asks have gone out (default 2, hard cap 3). Once the last ask has sat unanswered for `ask_every_h` hours the item is archived and reported once. Any `set` resets the count. Asks and the archive notice only go out between 08:00 and 20:00 (`ONTRACK_ASK_HOURS`); an explicit `ask-at` time is exempt.
6. **Reminders wait for an answer.** A reminder is not finished by delivery. It follows up like any other item unless added with `--no-followup`. Instructions default to no follow-up.

If nothing is due, it prints `{"wakeAgent": false}`.

## Instruction lifecycle

```
tick prints INSTRUCTION  ->  BMO: start ID  ->  does the work  ->  done ID  |  fail ID
fail ID: delay > 0 and retries left  ->  retry_scheduled, tick re-fires after the delay
         delay 0 or no retries left  ->  status failed, next tick prints FAILED, BMO asks the user
retry ID (user said yes)             ->  re-fires on the next tick, retry budget resets
```

## Failure behavior

- **Gateway down:** nothing fires. Items that came due are sent on the first tick after it returns.
- **Run lost mid-task:** the watchdog catches it after 30 minutes.
- **Database upgrades:** `conn()` migrates old databases on the first run and sets `PRAGMA user_version`. The current version is 3.
