# Market cycle framework: declaration, durable state, reconcile, restart

Status: design for S1 (#132), 2026-12-27. **Section L is the current contract**; sections A to K are the design history and use the older words bucket (now stage) and activity (now task). Companion to [market-cycle.md](market-cycle.md) (terms, bucket table, sprints) and [market-cycle-reconcile.md](market-cycle-reconcile.md) (conflicts, decisions). This document is the implementation contract for the framework itself. Anything not read in code is marked UNVERIFIED.

Sources read: committed `backend/api/algo/market_cycle.py`, `market_cycle_day_start.py` and their tests on `feature/market-cycle`; in the main checkout `background.py`, `background_tasks/{session_cycle,data_refresh,market_content,pnl_sync,pnl_sync_guard,post_market}.py` (outlines plus the scheduling, marker and recovery code; not every function body), `algo/nav_schedule.py`, `algo/market_lifecycle_handlers.py`, `helpers/exchange_clock.py`, `helpers/post_market_markers.py`, `shared/helpers/{market_times,settings,session_anchor}.py`, `database.py`, `database_migrations.py`, `models_ops.py`, `models_sys.py`.

## 0. The eight operator requirements and where each is met

| # | Requirement | Section |
|---|---|---|
| 1 | Cycle created first, with timelines and bucket names | A.1 |
| 2 | Activities added to a bucket at declaration time | A.2 |
| 3 | Execution in dependency order; each activity names its parents | A.2, C |
| 4 | Robust, resilient, survives restart | B, D |
| 5 | Time triggers and a day rule (all / open / closed days) | A.1, C.2 |
| 6 | Everything a restart needs is persisted | B |
| 7 | Last run timestamp and status recorded | B.1, E |
| 8 | Audit gaps closed | C, D, H |

## A. Two phases and the declaration API

Phase 1 (import time) builds an immutable registry. Phase 2 (run time) is the reconcile pass over that registry plus the durable table. Nothing in phase 2 can add a bucket or an activity.

### A.1 The cycle and its buckets are declared first

One module, `backend/api/algo/market_cycle_buckets.py`, declares the cycle and every bucket in trigger order. Activity modules import a bucket from it; a bucket is never created as a side effect of an activity (the committed code registers a bucket lazily inside the decorator; that goes).

```python
CYCLE = Cycle("market")                       # one registry, MARKET_CYCLE

day_start = CYCLE.bucket(
    "day_start",
    trigger=at(mt.holiday_refresh_time),      # callable(cycle_date) -> aware IST datetime
    day_rule=EVERY_DAY,
    window=until(at(lambda: mt.SESSION_RESET)),
)
close_reset = CYCLE.bucket(
    "close_reset", trigger=at(lambda: mt.SESSION_RESET),
    day_rule=MARKET_OPEN_DAYS, exchanges=("NSE",),
    window=until(at(lambda: pnl_sync_guard.PNL_SYNC_RESUME_DEADLINE)),
)
mcx_close = CYCLE.bucket(
    "mcx_close", trigger=gate_close("MCX"),   # exchange_schedule row of cycle_date; may be 23:30 or 23:55
    day_rule=MARKET_OPEN_DAYS, exchanges=("MCX",),
    window=until(next_day(at(lambda: mt.SESSION_RESET))),
)
maintenance = CYCLE.bucket(
    "maintenance", trigger=next_day(at(lambda: mt.POST_MIDNIGHT_GUARD)),   # cycle_date + 1, 02:00
    day_rule=EVERY_DAY, window=until(next_day(at(lambda: mt.HOLIDAY_REFRESH))),
)
```

Bucket fields: `key`; `trigger(cycle_date) -> datetime` (absolute, tz-aware IST); `day_rule` in `{every_day, market_open_days, market_closed_days}`; `exchanges` (scope of the day rule, default `("NSE",)`; with several, `match="any"` or `"all"`); `window(cycle_date) -> datetime` (absolute end; required).

Decision: **`cycle_date` is the IST calendar date on which `day_start` triggers.** Every trigger and window is `f(cycle_date) -> absolute datetime`, so an MCX winter close (23:55, snapshot 00:10) and `maintenance` (02:00) of cycle D simply resolve to D+1 datetimes. No `time`-of-day comparison exists anywhere in the framework. `cycle_date` is not the trading-session date of `nav_schedule.session_date` (08:00 rollover); activities that need it derive it from `ctx.trigger_at`.

Decision: **trigger builders only.** `at(fn)`, `next_day(...)`, `gate_open(gate)`, `gate_close(gate)`, `gate_snapshot(gate)` (wraps `exchange_clock._anchor_snapshot_datetime`), `offset(trigger, minutes_fn)`. `at()` accepts a callable only, never a `time` literal; the existing ratchet `tests/test_market_hour_literals.py` covers the modules. `gate_*` resolve through `_effective_gate_rows_for_date(gate, cycle_date)`, falling back to the `market_times` constants only as those accessors already do.

### A.2 Activities are added to a bucket

```python
@close_reset.activity(
    "pnl_kite",
    needs=["prev_close_marker"],              # parents: must be DONE (or skipped)
    after=[],                                 # parents: must be SETTLED, any outcome
    done=marker_fresh_date(KITE_MTD_KEY),     # DB-fresh read; None = the framework row is the done source
    prod_only=True,
    timeout_s=2700, retry=Retry(interval_s=1800, max_attempts=5),
    late_ok=True, unknown_blocks=True,
    on_interrupt="retry", resource="playwright",
)
async def pnl_kite(ctx: Ctx) -> Outcome | None: ...
```

| Field | Meaning | Default |
|---|---|---|
| `key` | Unique across the whole cycle | required |
| `needs` | Parent names. Runs only when every parent is `done` or `skipped` | `()` |
| `after` | Parent names. Runs when every parent is settled (see B.2), including failed | `()` |
| `done` | `async (cycle_date) -> bool`, must honour the date argument; raises when unreadable | `None` (row is the source) |
| `prod_only` | Skipped on a non-prod branch | `False` |
| `timeout_s` | Hard limit per attempt | 300 |
| `retry` | `Retry(interval_s, max_attempts)`; interval counts from the END of the previous attempt | one attempt |
| `window` | Overrides the bucket window (absolute) | bucket window |
| `late_ok` | May START after the window when it never ran | `False` |
| `unknown_blocks` | Unreadable `done` blocks the run instead of running it | `True` |
| `on_interrupt` | `retry` or `fail`: what an attempt cut by a restart becomes | `retry` |
| `gate` | `async (ctx) -> bool`, extra "may run now" test | none |
| `resource` | Concurrency class (`broker`, `nfo_dump`, `playwright`, `db`) | none |
| `idle_gate` | Honour `is_engine_idle()` as the retired task did | `False` |

`run(ctx)` returns `None` (success claimed; verified through `done`), or `NotApplicableNow(reason)` (quota block, Claude gate: neither done nor failed, no attempt consumed, no alert), or raises `FinalFailure` (side effect already happened: failed, no further attempt), or raises (failed attempt). `Ctx` carries `cycle_date`, `now`, `trigger_at`, `attempt`, `boot` (first pass after process start).

### A.3 Validation

`register` checks one activity; `CYCLE.finalize()` runs once at startup before self-heal and raises on any violation (the API does not start with a broken registry; a test also calls it):

1. Bucket keys and activity keys are unique; a bucket's trigger and window resolve for a probe date and `trigger < window`.
2. Every name in `needs`/`after` exists (the committed code silently ignores an unknown parent, which then waits forever).
3. A parent is in the same bucket or an earlier one (bucket declaration order); no dependency cycle across `needs` and `after`.
4. Day-rule compatibility for `needs`: the parent's bucket must run on every day the child's does (`every_day` parent for any child; same rule and exchange scope otherwise). An `after` edge has no such restriction.
5. `retry.max_attempts >= 1`, `timeout_s > 0`, window no later than `cycle_date + 2 days 00:00` (so reconciling two cycle dates is always enough).
6. `on_interrupt="fail"` activities must not declare `retry` beyond one attempt.

## B. Persistent state (the restart contract)

### B.1 Table `market_cycle_runs`

One row per `(cycle_date, activity)`. Rows for a cycle date are materialised with `INSERT ... ON CONFLICT DO NOTHING` the first time a pass evaluates that date.

```sql
CREATE TABLE IF NOT EXISTS market_cycle_runs (
    cycle_date        DATE         NOT NULL,
    activity          VARCHAR(64)  NOT NULL,
    bucket            VARCHAR(32)  NOT NULL,
    status            VARCHAR(16)  NOT NULL DEFAULT 'pending',
    wait_reason       VARCHAR(24),            -- need | after | gate | retry | unknown_marker | calendar | capacity | idle
    blocked_by        VARCHAR(64),            -- root-cause activity key
    attempts          INTEGER      NOT NULL DEFAULT 0,
    trigger_at        TIMESTAMPTZ,            -- recomputed while pending, frozen at first start
    window_end_at     TIMESTAMPTZ,
    first_started_at  TIMESTAMPTZ,
    last_started_at   TIMESTAMPTZ,
    last_finished_at  TIMESTAMPTZ,
    last_success_at   TIMESTAMPTZ,
    next_attempt_at   TIMESTAMPTZ,
    last_duration_ms  INTEGER,
    last_error        TEXT,
    detail            TEXT,
    alerted_at        TIMESTAMPTZ,            -- the terminal alert was emitted
    lease_owner       VARCHAR(96),            -- host:pid:boot_id
    lease_expires_at  TIMESTAMPTZ,
    heartbeat_at      TIMESTAMPTZ,
    child_pid         INTEGER,                -- subprocess activities
    created_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (cycle_date, activity)
);
CREATE INDEX IF NOT EXISTS ix_mcr_open ON market_cycle_runs (cycle_date, status)
    WHERE status IN ('pending','waiting','running','not_applicable','blocked');
CREATE INDEX IF NOT EXISTS ix_mcr_bucket ON market_cycle_runs (cycle_date DESC, bucket);
```

The last-execution columns are the restart contract (operator addition, 2026-12-27). Each is written in the same UPDATE as the status change it belongs to, never later:

| Column | Written when | Restart question it answers |
|---|---|---|
| `last_started_at` | at the claim, before the body runs | did it run at all in this cycle (`NULL` = never) and when |
| `last_finished_at` | when an attempt ends, any outcome, and when an orphan is reaped | how it ended, and the base of the retry interval; `last_started_at > last_finished_at` (or finished `NULL`) with `status='running'` = an attempt that never ended |
| `last_success_at` | only on `done` | whether the last end was a success |
| `status`, `attempts`, `last_error` | with the above | terminal or not, how many tries are left, why it failed |

In logs and alerts these appear as `last_run` (= `last_started_at`) and `last_success` (= `last_success_at`), see E.

Migration approach (as this repo does it): an ORM model `MarketCycleRun` in a new `backend/api/models_market_cycle.py` (same pattern as `models_trade_fills.py`, keeps `models_sys.py` inside its size allowance), imported inside `_migrate_create_tables()` so `create_all(checkfirst=True)` creates it on a fresh or existing branch-local DB; plus `_migrate_market_cycle_runs(conn)` in a new `database_migrations_market_cycle.py`, called from `init_db()`, holding the idempotent `CREATE INDEX IF NOT EXISTS` for the partial index and any later `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`. The table is branch-local (`ramboq` / `ramboq_dev`), so prod and dev never share rows. Retention: 90 days, pruned by a `maintenance` activity (`market_cycle_prune`).

### B.2 Decision: a table, not settings markers

- `settings` is a per-process cache: `get_string()` serves `_CACHE`, which is loaded at boot and updated only by same-process writes. A subprocess write (`scripts/kite_console_pnl_sync.py`) is invisible; `entry_baseline_reconcile._tr_read_mtd_synced_through` already bypasses it for this reason.
- One settings key holds one value: it cannot hold yesterday's and today's cycle at once, which the post-midnight MCX close needs.
- A lease needs an atomic compare-and-set with a row count; a key/value upsert cannot give that.
- Attempts, timestamps, error and alert state are several typed columns per activity per day, and S8 needs to query them.

What stays in `task_markers.*`: the business done facts the activities already write (`prev_close_fix_date`, `holiday_refresh_date`, `market_status_report_date`, `close_summary_done_date`, `nav_compute_done_date`, `expiry_devolve_backfill_date`, the Kite MTD and Dhan "synced through" keys, the content quota and give-up markers). The framework never writes them. The framework's own in-memory `_ALERTED` set and `_STATES` dict are replaced by the table.

Decision: **the marker is the truth for "was the work done"; the row is the truth for "what the framework did".** A `done` probe is consulted only while the row is not hard-terminal. Marker says done: the row becomes `done` whatever its status (covers a CLI run and a subprocess write). Probes for subprocess-written markers use `marker_fresh(key)`, a direct single-key `SELECT` that raises on a DB error; `get_string()` is not allowed in a `done` of a subprocess activity (a registry test enforces it for the P&L activities).

### B.3 Status state machine

| Status | Meaning | Class |
|---|---|---|
| `pending` | Trigger not reached | open |
| `waiting` | Due, cannot start yet (`wait_reason`); also a failed attempt waiting for its retry time | open |
| `running` | Lease held by a live process | open |
| `done` | `done` probe true, or a clean run of a row-sourced activity | hard terminal |
| `failed` | Attempts exhausted, window closed with attempts used, or interrupted with `on_interrupt="fail"` | hard terminal |
| `missed` | Window closed, never started, `late_ok` false | hard terminal |
| `skipped` | Day rule false, or `prod_only` off prod | soft terminal |
| `not_applicable` | `NotApplicableNow` returned, or gate still closed | soft terminal |
| `blocked` | A `needs` parent is `failed`, `missed` or `blocked` | soft terminal |

Hard terminal: never changed by the framework again, on any pass or restart (only an explicit operator reset, see G.3). Soft terminal: no alert, counts as settled for `after`, and is re-evaluated on each pass until the window end (a corrected calendar turns `skipped` back to `pending`; a lifted quota block turns `not_applicable` back; a recovered root turns `blocked` back).

Allowed transitions: `pending -> waiting | running | done | skipped | missed | blocked`; `waiting -> running | done | failed | missed | blocked | skipped | not_applicable`; `running -> done | waiting(retry) | failed | not_applicable`; `skipped | not_applicable | blocked -> pending` (re-evaluation only, inside the window). Nothing leaves `done`, `failed` or `missed`. "Settled" for an `after` edge = any terminal class. A failed attempt that will retry is `waiting`, not settled (the committed code treats it as settled, so `pnl_sync_done` could fire while Kite is still retrying).

## C. Execution algorithm (one reconcile pass)

The heartbeat (30 s) and self-heal call the same `reconcile(now)`. An `asyncio.Lock` makes passes sequential inside a process; a pass never awaits an activity body.

1. **Clock and dates.** `now = timestamp_indian()`. Evaluate `cycle_dates = [now.date() - 1, now.date()]`, older first. Rule A.3(5) guarantees no open row is older.
2. **Materialise and load.** Insert missing rows for both dates, then load them in one query. Renew leases for activities this process is running (`heartbeat_at`, `lease_expires_at = now() + 120 s`, DB clock).
3. **Reap orphans.** A `running` row whose lease expired and whose owner is not this process is handled as in D.2.
4. **Order.** Buckets in declaration order, activities in a topological order of `needs + after` (stable by registration). One pass can therefore move a parent to `done` and consider its child.
5. **Per activity, skip hard-terminal rows, then:**
   1. *Trigger.* Compute `trigger_at = bucket.trigger(cycle_date)`. If the schedule cannot be resolved, `waiting(calendar)`. If `now < trigger_at`, `pending`.
   2. *Day rule.* `market_day(cycle_date, gate)` returns `OPEN | CLOSED | UNKNOWN` per exchange, from `_effective_gate_rows_for_date` (a row with a non-null `open_time` is OPEN; date overrides, special sessions and feed holidays are already applied there; an empty schedule cache is UNKNOWN, never fail-open or fail-closed). `market_open_days` needs OPEN, `market_closed_days` needs CLOSED, combined over `exchanges` by `match`. Rule false: `skipped`. UNKNOWN: `waiting(calendar)`. This is the ONE market-day function; the calendar-only `is_trading_day` path in the committed `_market_day` (which swallows a holiday-fetch error into an empty set) is removed.
   3. *Environment.* `prod_only` off prod: `skipped`. `idle_gate` and engine idle: `waiting(idle)`.
   4. *Done probe.* True: `done` (`last_success_at` kept if set, else now; detail "marker already set" when attempts = 0). Raises: with `unknown_blocks`, `waiting(unknown_marker)`; without, treated as not done.
   5. *Window.* `now > window_end`: never started and not `late_ok` gives `missed`; attempts used gives `failed` (no new attempt after the window); `late_ok` continues until the hard cap `cycle_date + 2 days`.
   6. *Parents.* Any `needs` parent `failed | missed | blocked`: `blocked`, `blocked_by` = the root's key (follow `blocked_by` up). Any `needs` parent `not_applicable`: `not_applicable`. Any `needs` parent open: `waiting(need)`. `skipped` parents are satisfied. Any `after` parent not settled: `waiting(after)`.
   7. *Gate and retry time.* Gate false: `waiting(gate)` (becomes `not_applicable` at the window end, no alert). `next_attempt_at > now`: `waiting(retry)`.
   8. *Capacity.* Global cap of 3 running activities, 1 per `resource`, and at least 5 s between two starts in a pass; over the cap: `waiting(capacity)`, picked up by the next beat. This is the stagger for self-heal and replaces the T+120 s / T+10 s separation for anything that moves into a bucket (the double-NFO dump guard is `resource="nfo_dump"`).
   9. *Claim (single flight).* One statement; zero rows means another pass or process owns it:
      ```sql
      UPDATE market_cycle_runs SET status='running', attempts=attempts+1,
             lease_owner=:me, lease_expires_at=now()+interval '120 seconds', heartbeat_at=now(),
             first_started_at=COALESCE(first_started_at, now()), last_started_at=now(),
             trigger_at=:trigger_at, wait_reason=NULL, updated_at=now()
       WHERE cycle_date=:d AND activity=:a AND status IN ('pending','waiting','not_applicable')
         AND attempts < :max_attempts
         AND (lease_expires_at IS NULL OR lease_expires_at < now())
      RETURNING attempts;
      ```
      The attempt is counted before the body starts, so a crash mid-run still consumes it. Then `spawn_retained(_execute(...))`.
6. **`_execute`.** `await asyncio.wait_for(act.run(ctx), timeout_s)`. Subprocess activities store `child_pid` and use `kill_and_reap` on timeout and cancel. Then, in one UPDATE guarded by `lease_owner = :me`:
   - `NotApplicableNow`: `not_applicable`, `attempts = attempts - 1`, `next_attempt_at = now + retry.interval_s`.
   - No exception and `done` probe true (or row-sourced): `done`, `last_success_at`.
   - Exception, timeout, or probe false ("run finished but the done marker is not set"): `last_error` set; if `attempts < max_attempts` and `now + interval < window_end`, `waiting(retry)` with `next_attempt_at = last_finished_at + interval_s`; else `failed`.
   - `CancelledError` (shutdown): `waiting(retry)`, `last_error = "interrupted by shutdown"`, lease cleared, re-raise.
7. **Alert once, at the root.** After the pass, every row that is `failed` or `missed` with `alerted_at IS NULL` logs ONE CRITICAL and then stamps `alerted_at` (emit first, stamp second: a crash between the two repeats the alert once rather than losing it). `blocked`, `skipped`, `not_applicable` never alert. `waiting(unknown_marker)` and `waiting(calendar)` alert once after 10 minutes in that state. The body is the standard line of section E (`bucket`, `trigger` HH:MM, `activity`, `state`, `last_run`, `last_success`, `attempts`, `detail`), with `blocks` (the dependants this root holds back, computed from the registry) appended to `detail`; `extra` adds `cycle_date` and the absolute trigger. Tags and `alert_event` stay as in the committed `_alert`.

## D. Restart and self-heal

### D.1 What is read
`CYCLE.finalize()`; the rows of yesterday's and today's cycle dates; the `done` probes of open rows (DB-fresh where declared); the schedule cache (`exchange_clock`). Nothing else: no in-memory latch survives or matters. `self_heal()` = reap orphans + one ordinary `reconcile(now)` with `ctx.boot = True`. It is called once from `on_startup` after `_preload_snapshot_sentinels()` and the cache hydration, guarded by a module flag, and is NOT inside the supervised heartbeat coroutine, so a heartbeat crash and supervisor restart never re-enters it. `ctx.boot` grants no bypass of attempts, windows or terminal state; the only reader is the content activities' documented "ignore the quota-block marker once per start" rule.

Every restart decision is taken from the persisted last-execution timestamps and status of the row, in this order (the `done` probe can only upgrade a row to `done`, never justify a re-run of a hard-terminal one):

| Row as found after restart | Reading | Decision |
|---|---|---|
| `last_started_at IS NULL`, open status | never ran in this cycle | run if due and inside the window; past the window: `missed` unless `late_ok` |
| `status='done'`, `last_success_at` set | ran and succeeded | never run again |
| `status='failed'` or `'missed'` | ran (or its window closed) and ended terminally at `last_finished_at` | never run again; alert only if `alerted_at IS NULL` |
| `status='waiting'`, `last_finished_at >= last_started_at`, `attempts < max` | last attempt ended in failure at `last_finished_at` | next attempt at `last_finished_at + interval_s`, never earlier because of the restart |
| `status='running'`, lease expired, no `last_finished_at` after `last_started_at` | orphan: the attempt started at `last_started_at` and never ended | D.2 |
| `status='running'`, lease still valid, other owner | another live process owns it | leave it |

### D.2 Orphaned `running` rows
A row is orphaned when `status='running'`, `lease_owner` is not this process and `lease_expires_at < now()` (on boot, the previous process's rows qualify as soon as the lease lapses; the boot pass also treats a row owned by the same host with a dead pid as lapsed immediately). Then: kill and reap `child_pid` if it is still alive and its command line matches; run the `done` probe; done gives `done`; otherwise `on_interrupt="retry"` gives `waiting(retry)` with `last_finished_at = now` and the normal interval and `max_attempts` (the interrupted attempt was already counted), and `on_interrupt="fail"` gives `failed` with "interrupted, outcome unknown" (alerts once). Verified 2026-12-27: `ramboq_api`, `ramboq_dev_api` and `ramboq_conn` all run `KillMode=control-group`, so a service stop kills the child; the reap is defence in depth.

### D.3 What is re-run, what never is

| Re-run | Never re-run |
|---|---|
| Open rows whose trigger has passed, inside their window, within `max_attempts` | `failed`, `missed`, `done` rows (a deploy never repeats a terminally failed Kite console login) |
| `late_ok` activities after their window (snapshots whose `done` probe shows no row, `nav_final` until the session roll) | An activity whose marker or snapshot row already exists (the probe wins) |
| Soft-terminal rows whose cause has gone, inside the window | An alert whose `alerted_at` is set |
| An interrupted `on_interrupt="retry"` attempt, after its interval | Sends (`market_status_report`, `close_summary`, the content give-up alert) and Playwright logins cut mid-attempt beyond their remaining attempts; sends are `on_interrupt="fail"` |

### D.4 Edges
- **Midnight.** At 23:50, 00:05 and 01:59 the pass evaluates yesterday's and today's cycle dates; the winter `mcx_close` (trigger 23:55 on D, snapshot 00:10 on D+1) and `maintenance` (02:00 on D+1) belong to cycle D and are reached through "yesterday". Nothing resets at midnight; a new cycle date only adds rows.
- **MCX DST.** `gate_close("MCX")` is re-resolved on every pass while the row is `pending`, so the value the 05:30 `calendar_refresh` syncs (23:30 or 23:55) is the one used; `trigger_at` freezes at the first start.
- **Schedule edited intraday.** Same mechanism; a trigger moved earlier makes the activity due on the next beat, moved later returns it to `pending`.
- **Clock unavailable or jumping.** Leases use the DB clock. A backward jump cannot re-run anything (terminal rows, counted attempts); a forward jump can only make work due or close windows, both visible on the card.
- **Calendar unavailable.** `UNKNOWN` never runs and never skips a day-ruled bucket: `waiting(calendar)`, one alert after 10 minutes, resolved on the first pass that can read the schedule. `every_day` buckets are unaffected.
- **DB unavailable.** The pass logs and returns; no activity starts without a claim. Running bodies continue; their final UPDATE retries with backoff, and if it never lands the lease expires and D.2 applies.

## E. Observability

- **Routes (`routes/market_cycle.py`, admin guard: `admin` or `designated`).** `cycle` is the ISO-2 code (default `IN`); an unknown code is 404. No route makes a broker call itself, so no closed-hours gate applies.
  - `GET /api/admin/market-cycle?cycle=IN&cycle_date=YYYY-MM-DD&days=1`: the persisted runs, newest cycle date first (`days` 1 to 7).
  - `POST /api/admin/market-cycle/reconcile?cycle=IN`: asks for ONE ordinary reconcile pass (the heartbeat's own: same lock, attempts, windows and terminal states; never a boot pass; no task key, no force). Replies 202 `{"started": bool, "reason": null | "busy" | "starting"}` without waiting for the pass. `busy`: a pass is running or already asked for (nothing is queued). `starting`: the start pass has not succeeded yet. The pass runs in its own task, so a dropped request cannot cut a claim. A started request is audit-logged. A pass also starts whatever is due, exactly as the next heartbeat would.
  - `POST /api/admin/market-cycle/{cycle_date}/{task}/reset`: G.3 question 4. It accepts any `done`, `failed` or `missed` row, **including `send` and `never_repeat` tasks**: unless the task's `done` marker is set, a reset inside the window runs the body again, so a send can go out twice. `pnl_kite` has no `done` probe: a reset of its failed row before the resume deadline grants new attempts, and each may log in to the Kite Console. The card does not offer reset.
- **Card data** (the real `GET` shape; a task with no row yet is left out of `tasks`):
  ```json
  {"cycle": "IN", "now": "2026-12-28T08:45:00+05:30",
   "days": [{"cycle_date": "2026-12-28", "stages": [
     {"key": "0800-all-open", "trigger_at": "...", "window_end_at": "...", "counts": {"waiting": 1},
      "tasks": [{"key": "pnl_kite", "task": "pnl_kite", "stage": "0800-all-open", "cycle_date": "2026-12-28",
        "cycle_code": "IN", "status": "waiting", "wait_reason": "retry", "blocked_by": null,
        "days": "nse_open", "day_verdict": "open", "catchup": "five_tries", "needs": [], "after": [],
        "attempts": 2, "max_attempts": 5, "interruptions": 0,
        "trigger_at": "...", "window_end_at": "...", "first_started_at": "...", "last_started_at": "...",
        "last_finished_at": "...", "last_success_at": null, "next_attempt_at": "...", "resume_at": null,
        "updated_at": "...", "last_duration_ms": 412000, "last_error": "timeout after 2700s",
        "detail": null, "alerted_at": null, "alerted": false}]}]}]}
  ```
  `status` is one of `pending`, `waiting`, `running`, `done`, `skipped`, `not_applicable`, `blocked`, `failed`, `missed`. `trigger_at` / `window_end_at` of a stage are null while the calendar has no hours.
- **Card** (`frontend/src/lib/MarketCycleCard.svelte` on `/admin/health`, admin roles only): current and previous cycle, stages in the route's order, per task status, last run, last success, attempts and error or wait reason; search, download (CSV), full screen; a "Reconcile now" button.
- **Log and alert line (one format, mandatory, operator addition 2026-12-27).** Every reconcile log line about a task (each transition, each self-heal decision, each orphan reap) and every alert body is built by ONE formatter, `market_cycle_log.fmt_task(row)`:
  ```
  [MARKET-CYCLE] cycle=<code> stage=<key> at=<HH:MM> task=<key> state=<state> last_run=<ISO or never> last_success=<ISO or never> attempts=<n> detail=<...>
  ```
  `at` is the `HH:MM` of the row's `trigger_at` in the cycle's time zone (`unresolved` while there is none); `last_run` is `last_started_at` and `last_success` is `last_success_at`, both ISO 8601 with offset (`2026-12-28T08:00:31+05:30`) or the literal `never`; `detail` is last and free text (wait reason, `blocked by <root>`, last error). Transitions log at INFO, the terminal root cause at CRITICAL (C.7). `extra` carries the same keys plus `cycle_date`, the absolute `trigger_at`, `last_finished_at`, `duration_ms`, and `from_state` (transitions) or `max_attempts` and `blocks` (alerts).
- **Metrics worth keeping:** start lag (`last_started_at - trigger_at`), duration, attempts per task per day, time spent `waiting` by reason, count of `missed`/`failed` per week, pass duration and heartbeat age (a heartbeat older than 120 s is itself a health signal for `/health`).

## F. Migration of existing schedulers

| Existing code | Bucket / activity | Done source |
|---|---|---|
| `_task_holiday_refresh`, `_hr_needs_catchup` | `day_start` / `calendar_refresh` | `task_markers.holiday_refresh_date` |
| `_ds_tick_market_status_report` | `day_start` / `market_status_report` (window ends at the earliest open, `on_interrupt="fail"`) | `task_markers.market_status_report_date` |
| `_spawn_daily_content_refresh`, `_daily_content_refresh_cycle`, the `_task_market` startup spawn | `day_start` / `content_market`, `content_news`, `content_outlook`, `content_digest` | market/news/outlook rows by date; give-up marker |
| `_ds_tick_prev_close_fix`, `_sg_recover_close_reset` | `close_reset` / `prev_close_marker` | `task_markers.prev_close_fix_date` |
| `_ds_tick_draft_sweep` | `close_reset` / `draft_sweep` | row |
| `_daily_pnl_sync_cycle`, `pnl_sync_guard`, `_pnl_sync_resume_after_restart` | `close_reset` / `pnl_kite`, `entry_baseline`, `tradebook_gap_check`, `pnl_dhan`, `pnl_dhan_derive`, `pnl_sync_done` | Kite MTD and Dhan "synced through" markers (DB-fresh); row for the rest |
| `_ds_tick_ticker_restart`, `_sg_recover_ticker_connect` | `session_open` / `ticker_connect` | ticker calendar verdict |
| `_task_sparkline_warm`, `_task_instruments`, `_task_chain_instruments` | `session_open` / `sparkline_warm`, `instruments`, `chain_instruments` (every day) | row |
| `_task_expiry_check` | deleted (dead log line) | none |
| `_ds_tick_nonmcx_unsub`, `_sg_recover_nonmcx_close`, NON-MCX `_snapshot_fire`, lifecycle `_snapshot_nav` / `_snapshot_movers`, `_run_strategy_snapshot_once` | `equity_close` / `nonmcx_unsub`, `nonmcx_snapshot`, `nav_interim`, `movers_snapshot`, `strategy_snapshot` | `daily_book` / NAV / strategy rows for the session |
| `_ds_tick_mcx_stop`, `_sg_recover_mcx_close`, MCX snapshot, `_run_nav_compute_once`, `_run_close_once`, lifecycle `check_close_snapshot`, `_ds_tick_expiry_devolve_backfill`, `_task_broker_issue_daily`, `_task_visitor_log_daily` | `mcx_close` / `mcx_ticker_stop`, `mcx_snapshot`, `nav_final`, `close_summary`, `snapshot_health`, `devolve_backfill`, `broker_daily`, `visitor_log` | `daily_book` rows; `nav_compute_done_date`; `close_summary_done_date`; `expiry_devolve_backfill_date`; row |
| `_run_monthly_statement_once`, `_task_hedge_proxy_regression` (02:30), `_run_late_night_once` (02:30), `_task_sim_cleanup` (03:00), `_task_purge_persistence_caches` (03:10), `_task_mcp_audit_cleanup` (03:15), the four purges (03:20-03:35), `_task_perf_snapshot` (04:00), `_task_purge_perf_snapshots` (04:05), the news retention purge | `maintenance`, chained with `after` in that order (the chain replaces the literal minutes) | row |

UNVERIFIED in this table: the exact schedule of `_task_sparkline_warm`, `_task_broker_issue_daily`, `_run_monthly_statement_once` and `_run_strategy_snapshot_once`, and the done evidence available for the snapshot activities; each sprint's characterisation test settles its own rows.

Cutover recipe, per bucket and per sprint:
1. Characterisation test of the legacy task first (what it runs at which minute, on which days, after a restart).
2. Declare the activities; `done` adapters read the existing markers. No marker data is moved or rewritten.
3. One setting per bucket, `market_cycle.<bucket>_mode` in `{off, shadow, on}`, read DB-fresh once at boot (never switched while running). `on`: the framework runs the bucket. `off`: it ignores it. `shadow` (strict buckets S4 and S7): the framework evaluates and records what it would start, with `detail="shadow"`, and runs nothing.
4. In the SAME commit the legacy entry point checks the same setting and returns when the mode is `on` (the loop body, the SessionGuard block, the startup spawn). Exactly one owner exists at any mode.
5. A second setting, `market_cycle.<bucket>_since`, is written on the first boot at mode `on` with the first cycle date whose trigger is still in the future. Earlier cycle dates are not materialised for that bucket, so a mid-day cutover neither repeats what the legacy task did nor raises a false `missed`.
6. After three clean prod cycles the legacy code and the mode check are deleted (same sprint's follow-up commit), and the "no wall-clock sleeper outside the registry" allow-list shrinks.

## G. Tests, risks and open questions

### G.1 Test strategy
The store is an interface with two implementations: `MemoryStore` (unit tests, same semantics including the conditional claim) and `DbStore`. The clock is injected.

- **Restart property test:** for a synthetic registry and for the real one with stub bodies, simulate a full cycle with a kill and restart at every minute from 00:00 on D to 05:30 on D+2. Invariants: no activity body starts more than `max_attempts` times; none starts after a hard-terminal status; none starts before its parents allow; the final status set equals the uninterrupted run's; alerts emitted per row at most once (twice only across the emit/stamp crash point).
- **Named cases:** restart at 23:50, 00:05 and 01:59 with a 23:55 MCX close; NSE holiday with an MCX evening session (`close_reset` skipped, `mcx_close` runs); Saturday and Sunday (only `every_day` and `market_closed_days` buckets); a weekend special session; terminal failure then three restarts (zero starts); hung run (timeout, attempt counted, retry interval measured from the end); subprocess-written marker (cache says no, DB says yes: `done`); unreadable marker with and without `unknown_blocks`; two processes and two passes racing one claim (exactly one start); orphan with `on_interrupt` retry and fail; `NotApplicableNow` consumes no attempt and never alerts; a `skipped` parent does not strand its child; a failed root produces one alert naming its dependants; DST change between materialise and trigger; empty schedule cache (`waiting(calendar)`); heartbeat supervisor restart does not self-heal again; `finalize()` rejections (unknown parent, cycle, later-bucket parent, day-rule mismatch, literal trigger).
- **Ratchets:** registry test that every P&L `done` uses a DB-fresh reader; the wall-clock-sleeper allow-list (S2).

### G.2 Risks
- A `run` body that blocks in a thread cannot be cancelled by `wait_for`; the attempt is recorded as timed out while the thread may still finish. Activities wrapping executor work must be idempotent, or have a subprocess body.
- `done` probes that ignore their date argument (the three committed `day_start` probes do) would report yesterday's cycle from today's data. Fixed in S1 (H.14).
- Durable terminal failure removes today's implicit "restart to retry". Without a reset path the operator has no retry lever (G.3, question 4).

### G.3 Open questions for the operator (recommended pick first)
1. **`maintenance` placement.** Recommended: last bucket of cycle D, at D+1 02:00 (as in the agreed table; lets it depend on the closes). Alternative: first bucket of the calendar day.
2. **Market-day source.** Recommended: the `exchange_schedule` rows through `exchange_clock` for every bucket, tri-state. This changes `close_reset` from the calendar-only NSE check of reconcile decision 6; the S3 characterisation test must show the two agree on a year of dates before the switch. Verified 2026-12-27: see section I.
3. **Sends cut by a restart.** Recommended: at most once (`on_interrupt="fail"`, one CRITICAL "outcome unknown"). Alternative: at least once (possible duplicate report).
4. **Reset of a hard-terminal row.** Recommended: one admin-only, audit-logged `POST /api/admin/market-cycle/{cycle_date}/{activity}/reset` in S1 (sets `pending`, attempts 0, clears `alerted_at`), the only write on the route. Alternative: SQL by hand until S8.
5. **Shadow mode** for S4 and S7. Recommended: yes, one prod cycle each.
6. **Per-attempt history table.** Recommended: no; logs plus the latest-attempt columns are enough.
7. **Retention.** Recommended: 90 days.
8. **Dev.** Recommended: dev runs the framework on its own table; content and sync stay `prod_only`; ticker and snapshot activities keep whatever gate their legacy task had (`idle_gate`). Verified for `day_start` (section I); UNVERIFIED for later buckets until their sprint.
9. **Multi-worker.** Prod runs `--workers 1`; the lease is for deploy overlap, a stuck old process and the CLI. No leader election is designed.

## H. Changes S1 must make to the committed `market_cycle.py`

1. Declare the cycle and buckets first (`Cycle`, `CYCLE.bucket(...)` in `market_cycle_buckets.py`); remove the lazy `register_bucket` inside `Bucket.activity`.
2. `trigger` and `window` return absolute aware datetimes for a `cycle_date`; delete `datetime.combine(ctx.day, bucket.trigger(...))` in `_due` and every `now.time()` comparison (`_terminal`, `_past_window`).
3. Replace `day_condition` (`every_day | market_day`) with `day_rule` (three values) plus `exchanges`/`match`.
4. Replace `_market_day` with the tri-state `market_day(cycle_date, gate)`; remove the `except: holidays = set()` fail-open.
5. Replace `_STATES` (keyed by activity, one day) with the store keyed by `(cycle_date, activity)`; add `MemoryStore` and `DbStore`; add the model, the migration and `init_db` wiring (B.1).
6. `reconcile` evaluates yesterday and today, under an `asyncio.Lock`, in bucket then topological order.
7. Remove the self-heal bypass (`or ctx.self_heal` in `_retry_ok`); keep `ctx.boot` as information only; guard `self_heal` to run once per process.
8. Replace `retry_s`/`retry_until` with `Retry(interval_s, max_attempts)`; count attempts durably at claim; measure the interval from `last_finished_at`, not `last_attempt` (the start).
9. Add `timeout_s` with `asyncio.wait_for`; subprocess bodies record `child_pid` and use `kill_and_reap`.
10. `_is_done` returns true / false / unknown; add `unknown_blocks`; add `marker_fresh()`.
11. `_may_run`: a `skipped` need is satisfied; a terminally failed need gives `blocked` with `blocked_by` and NO alert (delete `_alert(..., WAITING, ...)`); a retrying parent is not settled for `after`; a `not_applicable` need propagates.
12. Add the `NotApplicableNow` outcome; `content_market` and `content_outlook` return it for the quota block and the Claude gate instead of returning silently (today that path ends as `failed`, "done marker is not set").
13. `late_ok` defaults to `False`; add the per-activity `window`; a closed window with attempts used is `failed`, a gate still closed at the window end is `not_applicable`.
14. Make the `day_start` probes honour their date (`_market_done`, `_news_done`, `_outlook_done` currently answer for "today"); convert `day_start`'s trigger and `_retry_until` to absolute datetimes.
15. Single flight through the conditional claim UPDATE and lease; keep `_TASKS` only as the in-process handle list; renew leases on each beat; add orphan reaping (D.2) and `on_interrupt`.
16. `CancelledError` in `_execute` writes `waiting(retry)` and clears the lease (it now sets in-memory `PENDING` only).
17. Replace `_ALERTED` with `alerted_at`; alert only `failed`/`missed` roots (plus the two 10-minute unknown states); build every activity log line and alert body with the one formatter of section E (`bucket= trigger= activity= state= last_run= last_success= attempts= detail=`), with `cycle_date`, the absolute trigger and `blocks` in `extra`.
18. Add the capacity cap, per-`resource` cap, start spacing and `idle_gate`.
19. Add `CYCLE.finalize()` with the A.3 checks (unknown parent, earlier-bucket rule, day-rule compatibility, callable-only triggers) and call it at startup and in a test.
20. Add the bucket mode and `since` settings (F) and the read-only route (E); wire `finalize`, `self_heal` and the supervised heartbeat into `on_startup`; delete the 05:30 loop and catch-up, `market_startup_catchup` and the content spawn behind `day_start`'s mode check.
21. Rework the committed tests to the new API (`Ctx.cycle_date`, store fixtures) and add the G.1 cases; `test_self_heal_ignores_retry_limits_and_runs_unfinished_in_order` is inverted (a restart respects the limits).

## I. Verification results and corrections (2026-12-27, decision-by-claude)

This section overrides sections A to H where they differ.

**Verified.**
- `KillMode=control-group` live on all three services.
- MCX evening on an NSE holiday: NON-MCX is closed by the feed-holiday overlay; MCX stays open unless the date is in `MCX_FULL`. The MCX row still says `open_time` 08:00, so `gate_open("MCX")` is wrong for an evening-only day (settle in the sprint that first uses it).
- Weekend special sessions: C.2 was wrong. `_effective_gate_rows_for_date` never reads `market_special_sessions` and `exchange_schedule` has no date rows, so the 2026-11-08 Muhurat resolves CLOSED. The legacy `is_trading_day` check misses it too (S3 characterisation must expect the difference).
- `day_start` dev gates: `calendar_refresh` runs on prod and dev with no idle gate; content is prod only; `market_status_report` runs on both and is silent when the engine is idle.

**`market_day()` (H.4).** Map exchange to gate first (`NSE` is gate `NON-MCX`). Await `exchange_clock.refresh()` once per pass. UNKNOWN when the schedule cache is empty OR the gate's holiday set was never loaded. No rows from a loaded cache is CLOSED. A special session with `start_time < end_time` makes the date OPEN; zero-width rows are ignored. This lives in `market_day()` only; `exchange_clock` is unchanged.

**Corrections.**
1. Cutover: F.3 to F.6 apply to `day_start`. The legacy schedulers deleted in the WIP commit are restored and gated on `market_cycle.day_start_mode`; they are deleted after three clean prod cycles.
2. `content_digest` has its own window, later than the bucket's, because its gate opens at the bucket window end.
3. A `late_ok` `day_start` activity may start late only until the end of `cycle_date` (content bodies write today's rows).
4. Single-date marker probes (calendar, status report) test `marker >= cycle_date`.
5. Cancellation honours `on_interrupt`: `fail` writes `failed`; so does `retry` with no attempts left.
6. `starts_at` stays an activity field. A.3(6) is dropped: `on_interrupt` governs interruptions only, so the status report keeps its retry after a raised send error. Engine idle at window end is `not_applicable`.
7. Restart catch-up runs content that never started in the cycle; a terminally failed row stays failed until the admin reset. This changes the #48 behaviour.


## J. S1 as built (2026-12-27, decision-by-claude)

Overrides A to I where they differ.

- **Modules** (`backend/api/algo/market_cycle*`): `_types` (declaration, `finalize`), `_buckets`, `_store` (Memory / DB), `_calendar` (`market_day`), `_eval`, `_exec` (run, orphan reaping), `_log` (the one line), `_mode`, `market_cycle.py` (`Engine`), `_day_start`.
- **Default mode is `off`** (F names none): no behaviour change until `market_cycle.day_start_mode` is set to `on`; a seeded setting (`/admin/settings`), read once per process together with `since`, so a change needs a restart.
- **One owner:** legacy stands down only when mode is `on` AND the date is on or after `since`. A boot at any other mode clears `since`. A DB error while resolving leaves both sides at `off` for that process.
- **Late start:** `late_ok` allows one start of a never-run activity after its window; no retry after the window (C.5.5). An afternoon failure therefore goes straight to the digest, as legacy did.
- **P&L sync** stays with `_task_holiday_refresh` in every mode; at mode `on` that loop skips only content, calendar, token refresh and its marker.
- **Not built in S1:** child-process kill on orphan reap (no S1 activity spawns one), `market_cycle_prune` (maintenance bucket), 90-day retention, `detail="shadow"` beyond the generic engine handling.

## K. Step 1a (2026-12-27, decision-by-claude)

Overrides A to J where they differ.

- **One mode.** No `off` / `shadow` / `on`, no `since`, no `cycle_owns`: the market cycle owns `day_start`. Removed: the 05:30 loop's calendar and content work, the content retry loop and startup catch-up, the status-report tick, `gate_sleep`. Kept in `_task_holiday_refresh`: the P&L spawn and resume-after-restart, which read the marker `calendar_refresh` writes. Rollback is revert and redeploy. Sections F, G (cutover) and J's mode bullets are history.
- **Claude publish gate** is the `gate` of `content_market`, re-checked each pass. The status report window ends one second before the earliest open.

- **Interrupted attempt** (shutdown or orphan reap, `on_interrupt="retry"`): the attempt is given back, the row is due at once, even past its window (`resume_at`), and `interruptions` counts it; at 3 the row is `failed`. `on_interrupt="fail"` is unchanged.
- **Per boot** (`retry_on_boot`: `calendar_refresh` and the four content activities, never sends): an unfinished row, `failed` included, gets one new attempt per process (not past the interruption cap or the late cap); `alerted_at` is kept. A boot pass that fails is repeated on the next beat. Replaces "a terminal failure stays" (I.7).
- **Market day** is 05:30 to 05:30. An earlier calendar date gets new rows only while the activity's window is open. Past `late_until`, an open row is `not_applicable` with no alert.
- **Bounds:** store calls, done probes, gates and the schedule refresh 20 s; hydration wait 60 s; broker token refresh runs in a thread; `market_cycle_heartbeat_age_s` is in `GET /api/admin/health`.
- **`news_purge`** is its own prod-only activity, so fresh news no longer skips the retention purge.


## L. Simplified model (2026-12-27, admin decisions, #132)

Log and alert line: `stage= at=HH:MM task= state= last_run= last_success= attempts= detail=`.

Overrides A to K.

**Words.** cycle > stage > task. Stage names are fixed labels, `<usual time>-<market>-<event>`: `0530-all-start` (was day_start), `0800-all-open` (close_reset and session_open merged; order comes from task needs), `1530-nse-close` (equity_close), `1700-cds-close` (currency close, time from the calendar), `2330-mcx-close` (mcx_close), `0200-all-maint`. Stage order is the cycle's declaration order, never the name; log lines carry the run time as `at=HH:MM`. The run time comes from the stage's `at` and the calendar (MCX may run 23:55); never parse a name. `0530-all-start` and `1700-cds-close` (no tasks yet) are declared today. Currency opens at 09:00 (`market_cycle_calendar.hours`); open-time tasks stay in `0800-all-open` unless one must wait for 09:00.

**Layout.** `market_cycle.py` (the engine), `market_cycle_types.py` (declaration and `catchup` values), `market_cycle_stages.py` (stages and the task modules), one tasks file per stage (`market_cycle_start.py`), plus `_store`, `_log`, `_calendar`. Adding a task touches only its stage's file.

**Declaration.** `@start.task(key, days=, catchup=, uses=, needs=, done=, at=, until=, after=, gate=, prod_only=)`. `days` (required): `every_day`, `nse_open`, `mcx_open`, `either_open` (NSE or MCX), `cds_open`. `uses` (required, `()` if none) lists the setting keys the task reads; saving one gives that task what a restart would give it ([live-settings.md](live-settings.md)). `done` is the evidence that the work happened, not a rule. The only overrides are at, until, after, gate, prod_only, covered, limit_s, per_process, slotless.

| catchup | Attempts, interval, timeout | Late start | New attempt per restart | Cut by a restart | Engine idle |
|---|---|---|---|---|---|
| ALWAYS | 40, 30 min, 900 s | until the end of cycle_date | yes | given back | ignored |
| NEVER_REPEAT | 3, 5 min, 300 s | never | no | failed, outcome unknown | waits |
| IN_WINDOW | 3, 5 min, 300 s | never | no | given back, inside the window only | ignored |
| LATE_ONCE | 1, 5 min, 300 s | until the end of cycle_date | no | given back | ignored |

`0530-all-start`: calendar_refresh and the four content tasks are ALWAYS, market_status_report is NEVER_REPEAT, news_purge is LATE_ONCE. LATE_ONCE has one attempt because news_purge, its only user, had one; the P&L sprint sets the number it needs.

**No leases.** One uvicorn worker per environment (`webhook/ramboq_api.service`, `ramboq_dev_api.service`: `--workers 1`, `KillMode=control-group` live, restart stops before it starts); `ramboq_conn` never runs the cycle; dev and prod have separate tables. So the start pass treats every `running` row as interrupted, and a later pass does so only for a row whose task here ended without recording its result. The claim stays conditional on status and attempts. Running a second process over the same database (for example a local `run_api.sh` against a server DB) is not supported.

**Table.** `market_cycle_runs(cycle_date, task, stage, ...)`, complete from `create_all`; no lease columns, no ALTERs.

**Health.** Public `GET /health` returns `market_cycle_heartbeat_age_s`; `deploy_check.py verify` prints it and fails above 120 s.

**Ratchet.** `test_market_cycle_timer_ratchet_2026_12_27.py`: an allow-list of self-scheduled loops under `backend/api` that only shrinks.


## M. Packaging only (2026-12-27, admin rule, #132)

Overrides A to L. The cycle owns scheduling, the run record and restart handling; tasks call the original business functions.

- **Content** calls `_dc_market_step`, `_attempt_outlook_refresh_if_ready`, the `_needs_refresh_today` checks, `_dc_news_step`, `_dc_retention_purge_step` and `_dc_giveup`. No `news_purge` task: the purge runs inside `content_news` (no done probe).
- **Quota block** is honoured, except by the startup catch-up (a restart outside 05:30-08:00 IST).
- **Calendar** retries only the pending exchanges; special-sessions warm, status prime, token refresh and marker run once, after the last round.
- **Windows:** calendar, market, news and outlook close at `SESSION_RESET` + 30 min so the last 08:00 pass happens.
- **ALWAYS** has no attempt timeout (the old loops had none).
- **Task time limit (#143).** `limit_s` on a task (an override, like `until`) cuts one attempt. The attempt then follows its `catchup` rules as any timeout does. The first cut raises a CRITICAL `market_cycle_task_overrun` ("running too long"), not repeated while the previous attempt also timed out. The four content tasks declare 900 s; no other task has a limit. A cut AI call keeps its thread until it returns and its result is discarded, so each AI market or outlook call runs on its own throwaway thread (news feeds keep their own network timeouts).
- **Status report:** an idle engine marks the day done, as before. `idle` is no longer a `catchup` property.
- **One alert for content:** a failed or missed content task raises no engine CRITICAL when the give-up alert covers it (`covered` hook). The engine alert is kept when the give-up could not be raised: `content_digest` finished an attempt without it, or had not run 45 minutes after the content window (or after the failure, if later). `content_digest` itself is silent only once the give-up is out. `calendar_refresh`, `market_status_report` and unreadable-marker alerts are unchanged.


## N. Country-qualified cycles (2026-12-28, admin requirement, #131 / #132)

Overrides A to M.

- **One cycle per country.** `Cycle(name, code=, tz=, calendar=, day_starts_at=, day_rules=)`: ISO 3166-1 alpha-2 code, time zone, calendar provider (`refresh_schedule()`, `market_day(date, exchange)`, `hours(date, exchange)`), the start of its market day, its day rules (a task's `days` to exchanges), its done-marker names and its startup wait ([market-cycle-add-country.md](market-cycle-add-country.md)). Stages and tasks belong to their cycle. `market_cycle_stages.CYCLES` holds them; only `IN` is declared (`Asia/Kolkata`, `market_cycle_calendar`, 05:30, `every_day` / `nse_open` / `mcx_open` / `either_open` / `cds_open`). No US market support exists.
- **Engine.** One `Engine` per cycle (`market_cycle.engine(code="IN")`), each with its own supervised heartbeat (`bg-market-cycle` for IN, `bg-market-cycle-<code>` otherwise). Now, cycle date, day boundaries and stage times come from the cycle. `Cycle.at` / `Cycle.end_of_day` build triggers in its zone; the module-level `at` / `end_of_day` default to IN's, and `finalize` refuses a trigger or window in another zone.
- **Table.** Key `(cycle_code, cycle_date, task)`, `cycle_code` defaults to `IN`. A store is bound to one code and reads and writes only its rows. `upgrade_run_table` (after `create_all`, every start, idempotent) adds the column to a table built with the old key and swaps the key, keeping the rows.
- **Route.** `GET /api/admin/market-cycle` and the reset take `cycle=` (default `IN`, unknown code 404).
- **Log and alert line** starts `cycle=IN`; times are printed in the cycle's zone.
- **Health.** `market_cycle_heartbeat_age_s` is the oldest cycle's age (null while any cycle has no pass), so `deploy_check.py` is unchanged; `market_cycle_heartbeats` gives `{code: age}`.
- **Adding a country** takes a `Cycle` with its own calendar provider, its stages and task modules, and an entry in `CYCLES`. Settings markers used by IN's tasks are not code-qualified, so a second cycle needs its own.
- **Tests:** `test_market_cycle_country_2026_12_28.py` (synthetic second cycle, key upgrade on a throwaway PostgreSQL).


## O. Stage `0200-all-maint` as built (#136, 2026-12-28, decision-by-claude)

Overrides A to N for this stage. Code: `algo/market_cycle_maint.py`; test: `test_market_cycle_maint_2026_12_28.py`.

- **Window.** 02:00 after the cycle date until the end of that day, so a server down all night catches up at any daytime hour. After midnight the missed night is dropped with no alert; the next pass deletes by the same date conditions.
- **No `needs` / `after`.** The tasks are independent, as the loops were; a retrying or gated task must not hold the purges. The old clock times are per-task `at` offsets.
- **`catchup=ALWAYS` for all.** The other values carry a 300 s timeout; the loops had none. A failed body raises: retry every 30 min, one new attempt per restart. Two bodies still handle their own failures: a news purge leaves no yearly marker (the `done` probe keeps it open), and per-row regression or per-LP statement errors are recorded on the row.
- **`perf_snapshot`** is caught up only until 08:00: radon and Playwright never start during market hours.
- **Idle dev engine** holds only `monthly_statement` and `app_messages_prune` (gate), as the old cron did.

| at | task | was |
|---|---|---|
| 02:00 | `monthly_statement` | post-market cron slot |
| 02:30 | `app_messages_prune` | post-market cron slot |
| 02:30 | `hedge_proxy_regression` | own loop, also at boot |
| 03:00 | `sim_cleanup` | own loop, also at boot |
| 03:10 | `purge_persistence` | own loop |
| 03:15 - 03:35 | `mcp_audit_cleanup`, `purge_audit_log`, `purge_visitor_log`, `purge_impersonation_events`, `purge_admin_email_events` | own loops, also at boot |
| 03:40 | `purge_sparkline_rows` | new: `daily_book` sparkline rows older than 30 days, each symbol's latest kept |
| 03:45 | `news_retention_purge` (prod only) | inside `content_news` |
| 03:50 | `market_cycle_prune` | new: run records older than 90 days |
| 04:00 | `perf_snapshot` (disk backfill first, while the table is empty) | own loop |
| 04:05 | `purge_perf_snapshots` | own loop, also at boot |

Not moved: the 00:30 sparkline warm, and NAV, close summary and strategy snapshot in the post-market cron.


**Time limits** (#143 pattern): every task of this stage declares `limit_s` (900 s; 3600 s for
`monthly_statement`, `hedge_proxy_regression`, `perf_snapshot`), so a hung one gives its run
slot back, is alerted as running too long and is retried. A cut never splits an LP statement
send from its row (shielded), kills the perf-snapshot subprocess, and leaves a hung regression
call on its own throwaway thread. The mail socket has a 60 s timeout.


## P. Stage `0800-all-open` as built (#133, 2026-12-29, decision-by-claude)

Overrides A to O for this stage. Code: `algo/market_cycle_open.py`; tests:
`test_market_cycle_open_characterisation_2026_12_29.py`, `test_market_cycle_open_2026_12_29.py`.

- **Window.** `SESSION_RESET` to midnight of the cycle date; after it the day is dropped quietly.
- **`prev_close_marker`** (`nse_open`, ALWAYS; done = `task_markers.prev_close_fix_date` >= date).
  Writes no price. A late run after today's close snapshot marks without a transition.
- **`draft_sweep`** (`nse_open`, ALWAYS, needs the marker). Runs once per day; the run record,
  not process memory, holds that, so a restart no longer sweeps again. A failure, the draft query
  included (`_sweep_stale_drafts` now raises instead of returning 0), is retried every 30 min.
- **No `price_reset` task.** The 08:00 rule (price = previous close until the open, per
  exchange) is applied when rows are read: `helpers/price_for` (watched, quotes, movers) and the
  pre-open pin of positions / holdings. Server caches on those routes expire within 30 s.
- **P&L sync** is unchanged (#138): it polls the marker.
- **Ordering.** The marker waits for a free slot (3 tasks at once) behind earlier-stage tasks
  still running after a late restart. SessionGuard used to write it before any task started.
- **Deleted:** `_sg_recover_close_reset`, `_ds_tick_prev_close_fix` (the NSE-open-time tick),
  `_ds_tick_draft_sweep`, `_draft_sweep_is_trading_day`.
- **Time limits** (#143 pattern): both tasks are cut after 300 s, alerted as running too long and
  retried 30 min later, so one hung marker attempt delays the P&L sync by about 35 min instead of
  for good.

## Q. The P&L chain as built (#138, 2026-12-29, decision-by-claude)

Overrides A to P for these tasks. Code: `algo/market_cycle_pnl.py`; tests:
`test_market_cycle_pnl_characterisation_2026_12_29.py` (written against the old scheduler first).

| Task | Needs / after | Catch-up | Time limit |
|---|---|---|---|
| `pnl_kite` | marker | `five_tries`, not started at or after 22:00 | 3000 s |
| `entry_baseline` | marker; after `pnl_kite` | `once` | 1800 s |
| `pnl_dhan` | marker | `once`, not started at or after 22:00 | 1200 s |
| `pnl_dhan_derive` | `pnl_dhan` | `once` | 1200 s |
| `tradebook_gap_check` | marker; after `pnl_kite` | `once` | 900 s |
| `pnl_sync_done` | marker; after `pnl_kite`, `pnl_dhan` | `once` | 900 s |

- **All** are `nse_open`, prod only, with no `boot` grant: a restart continues the day's count.
- **No `done` probe.** The Kite MTD marker also advances when only the pnl report failed, so a probe
  on it would cancel that retry; the scripts read their markers fresh and exit before any login when
  nothing is due. The staleness watchdog reads the marker from the database, never the settings cache.
- **Alerts.** Exhausted Kite attempts raise the engine's CRITICAL (replaces the old "giving up" line).
  A Dhan step logs its own. A sync that never started is quiet, as before.
- **Deviation from #138:** `entry_baseline` runs after `pnl_kite` instead of needing it. A pnl-report
  failure exits non-zero but advances the tradebook marker the baseline gates itself on.
- **Changed from the old cycle:** derive-pnl no longer runs when the Dhan sync failed;
  `entry_baseline` runs once, after Kite settles; Kite and Dhan may run at the same time; no retry after 22:00 (was: until midnight); on a
  first start after 22:00 `entry_baseline` and the two checks still run, with no source sync.
- **Cut-over.** There is no migration of the old cycle-done marker: a deploy after 08:00 on a market
  day runs the chain once more that day. Deploy before 08:00 or on a closed day to avoid it.
- **Deleted:** `_task_holiday_refresh` (`bg-holiday-refresh`), `_spawn_daily_pnl_sync`,
  `_daily_pnl_sync_cycle`, the restart-resume and cycle marker, `wait_for_session_roll`.


## R. Session-open tasks as built (#134, 2026-12-29, decision-by-claude)

Overrides A to Q for these tasks. Code: `algo/market_cycle_session.py`; tests:
`test_market_cycle_session_characterisation_2026_12_29.py` (written against the old
schedulers first), `test_market_cycle_session_2026_12_29.py`.

| Task | Stage, time | Catch-up | Window | Limit |
|---|---|---|---|---|
| `ticker_connect` | 0800-all-open, 08:00 | `connect` (closed day asked every 5 min) | ticker window end | 120 s |
| `sparkline_warm_nonmcx`, `_mcx` | 0800-all-open, the gate's open | `once` | 10 min | 1800 s |
| `sparkline_warm_night` | 0200-all-maint, 00:30 | `once` | 10 min | 1800 s |
| `instruments` | 0800-all-open, 08:00 | `once` | end of day | none |
| `chain_instruments` | 0800-all-open, 08:02 | `once` | end of day | none |

- **All `every_day`, prod and dev, and `slotless`** (each had its own loop: none waits for a
  run slot or holds one).
- **Ticker.** The ticker's own calendar verdict stays in the body (it connects when the
  calendar is unreadable), so the day rule is not `nse_open` / `mcx_open`. The connection
  lives in the process: `per_process` reopens a `done` row on a start pass inside the window.
  `_start_kite_ticker` (start-up, any hour) is unchanged and counts from 08:00.
- **Sparklines** are not warmed by a restart (start-up warm stays off, OOM guard). A gate with
  no session today is not warmed.
- **Instruments.** The start-up loads stay one-shot and staggered (T+10 s chain, T+120 s
  full). The daily tasks wait for them and take a load made after their trigger as the day's.
  No time limit and no retry: a cut would leave the download thread running beside a second one.
- **Alerts.** A missed task, a warm cut by a restart and a failed dump (already logged) raise
  no engine alert.
- **Deleted:** `_ds_tick_ticker_restart`, `_sg_recover_ticker_connect`, the sleep loops of
  `_task_sparkline_warm` / `_task_instruments` / `_task_chain_instruments`,
  `_task_expiry_check` and the setting `algo.expiry_check_time`.

**Time limits added with S7 (#160, #143 pattern):** `price_close_*` 900 s, `price_settle_*` and
`price_fill` 1800 s, `calendar_refresh` 900 s. A cut is alerted as running too long and retried
like a failure. Price quotes and the broker token refresh run on their own throwaway thread;
the held-book write is shielded, so a cut never splits it.


## S. Close jobs part a as built (#139, 2026-12-29, decision-by-claude)

Overrides A to R for these tasks. Code: `algo/market_cycle_day_end.py`; test (written
against the old schedulers first): `test_market_cycle_day_end_characterisation_2026_12_29.py`.

| Task | Stage | Time | Days | Window end |
|---|---|---|---|---|
| `nonmcx_unsub` | 1530-nse-close | NSE close + 1 min | `every_day` | midnight |
| `mcx_ticker_stop` | 2330-mcx-close | MCX close + 1 min | `every_day` | 02:00 next day |
| `broker_daily` | 2330-mcx-close | MCX close + 15 min | `every_day` | 08:00 next day |
| `visitor_log` | 2330-mcx-close | `visitors.report_time_ist` (auto: MCX close + 5 min; 00:xx is the next morning) | `every_day` | 08:00 next day |

- **All** are `once`, `slotless`, prod and dev, and raise no engine alert (`covered`; a cut by
  the time limit is still alerted). Limits: 120 s, 60 s, 900 s, 900 s.
- **Ticker.** Both bodies keep the conn-service guard: prod and dev share that ticker, and with
  `RAMBOQ_USE_CONN_SERVICE` set neither job reaches it. `per_process` does them again after a
  restart inside the window. `nonmcx_unsub` stays at the NSE cash close although F&O (15:45)
  and CDS (17:00) still trade, as before.
- **Days of the ticker tasks.** The rule is the old one, `session_close()` of the gate: without a
  close the task is not applicable. `market_day()` is not used (#139 names it): it answers closed
  on a zero-width special-session row, where the old code still stopped the ticker.
- **Weekly visitor send.** `task_markers.visitor_weekly_sent_date` stops a second digest.
- **Changed.** No start-up runs: a restart no longer re-writes today's visitor report or
  re-aggregates yesterday's broker issues; a missed run is made up only inside its window
  (was: a missed Sunday digest up to 48 h later). `broker_daily` re-reads the day before on
  every run, so one missed night is filled by the next.
- **Catch-up end.** `broker_daily` and `visitor_log` use the stage's 08:00, past the 05:30 end of the
  market day.
- **Deleted:** `_session_guard`, `_sg_recover_nonmcx_close`, `_sg_recover_mcx_close`,
  `_ds_tick_nonmcx_unsub`, `_ds_tick_mcx_stop`, `_task_visitor_log_daily`,
  `_task_broker_issue_daily`, `next_mcx_close_fire`, the `bg-visitor-log` live setting.

## T. Close jobs part b as built (#135, 2026-12-29, decision-by-claude)

Overrides A to S for these tasks. Code: `algo/market_cycle_snapshots.py`; tests:
`test_market_cycle_snapshots_characterisation_2026_12_29.py` (written against the old loops
first) and `test_market_cycle_snapshots_2026_12_29.py`.

| Task | Stage | Time | Days | Window end |
|---|---|---|---|---|
| `nonmcx_snapshot` / `mcx_snapshot` | 1530-nse-close / 2330-mcx-close | the gate's snapshot time - 1 min | `every_day` (no session: gate) | snapshot time + 2 min |
| `nav_interim`, `movers_snapshot` | 1530-nse-close | NSE close | `nse_open` | midnight |
| `snapshot_health_nse` / `_mcx` | the two close stages | close + settled offset | `nse_open` / `mcx_open` | 08:00 next day |
| `strategy_snapshot` | 1530-nse-close | `nse_snapshot_time` (15:45) | `every_day` (no session: gate) | midnight |
| `nav_final` | 2330-mcx-close | MCX snapshot time, else NON-MCX's, else 16:00 | `every_day` | 08:00 next day |
| `close_summary` | 2330-mcx-close | `close_window()` (MCX close + offset, winter 23:59) | `every_day` (no MCX trading: gate) | 60 min |
| `devolve_backfill` | 2330-mcx-close | MCX close + `expiry.devolve_backfill_after_close_min` | `every_day` (no MCX row: gate) | 02:00 next day |

- **Writers are not merged.** `daily_book` still has the lifecycle `close` / `close_settled` handlers,
  the two snapshot tasks, `devolve_backfill` and the price tasks' late book write. The snapshot tasks'
  write is not redundant: when the settled write fails for an account, it is what stores the close + 15
  price, which the next session reads as previous close. Merging them would change stored rows.
- **The probe is the same code** (`_snapshot_probe_nse_mcx(gate)`), with the same per-gate sentinel as
  the `done` probe, so a restart with the close rows already stored writes nothing.
- **Lifecycle** keeps only `_snapshot_close`. `nav_interim` and `snapshot_health_*` wait for the
  lifecycle's event record (written after its handlers ran). Without a record they run 10 minutes after
  the process first looks (health: plus the settled offset), counted from the start and not from the
  trigger, so a restart does not run ahead of the lifecycle's replayed close. `nav_interim` and
  `movers_snapshot` are skipped when they run later than the settled offset and settled rows exist
  (the old replay rule).
- **Retries.** The snapshot, strategy and NAV tasks retry every heartbeat inside their window (`poll`).
  `close_summary` (`send`) retries while nothing was sent; a run cut by a restart is never retried.
- All are `slotless`, prod and dev, and raise no engine alert. `strategy_snapshot`, `nav_final` and
  `close_summary` wait while the engine is idle, as the old cron did.
- **Deleted:** `_task_daily_snapshot`, `_task_post_market_cron` (live settings `bg-daily-snapshot`,
  `bg-post-market-cron`), and the lifecycle registrations of the NAV, movers and health handlers.

