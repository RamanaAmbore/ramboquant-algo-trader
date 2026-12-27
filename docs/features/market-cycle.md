# Market cycle: buckets, activities and one restart reconcile

Status: design agreed with the operator 2026-12-27. Branch `feature/market-cycle`. Tracking issue: see "Issue trail".

## Standard terminology (use these words in code, logs, alerts, docs and issues)

| Term | Meaning |
|---|---|
| **Market cycle** | The ordered calendar of one IST session day: every bucket, in trigger order. One registry, `MARKET_CYCLE`. Not the same thing as an *expiry close cycle* (cycle 1 / cycle 2 of the expiry agent), which stays as named. |
| **Bucket** | A named time trigger in the market cycle. A bucket has a `key`, a `trigger` (the IST time for a given date, read from the exchange-schedule SSOT, never a literal), a `day_condition` (`every_day` or `market_day`) and a `window_end` (after it, an activity that never ran is `missed`, alerted, and not run late unless it says `late_ok`). |
| **Activity** | One unit of work assigned to exactly one bucket. It has a `key`, `needs` (activities, same or earlier bucket, that must be done first), `done(day)` (reads the existing done marker, no new state), `run(day)` (the existing function, unchanged), and an optional `retry` policy and `deadline`. |
| **Activity state** | `pending` (bucket not yet due), `waiting` (a need is not done), `running`, `done`, `failed`, `skipped` (day condition false, e.g. weekend/holiday for a `market_day` bucket), `missed` (past `window_end`, never ran). |
| **Reconcile** | The single pass that decides what to run: for the current session day, every bucket whose trigger has passed, run each activity that is not `done`, in dependency order. |
| **Self-heal** | Reconcile executed once at server start. It is the same function as the live tick, so a restart at any hour runs exactly the activities that have not run. |
| **Heartbeat** | The 30 s tick that calls reconcile. |

Rules:
1. **A new activity is added to a bucket** (one declaration). Nothing else schedules work: no `sleep until HH:MM`, no own marker/recovery logic, no own catch-up, no gate that polls another task's marker.
2. A bucket's trigger and day condition are declared once. A `market_day` bucket never runs on a weekend or holiday (this replaces every per-task calendar check).
3. Dependencies are `needs`, not time offsets. A failed need blocks its dependants (`waiting`, alerted once); independent activities in the same bucket still run.
4. Idempotency is the activity's own `done(day)`; reconcile may be called any number of times.
5. Long activities run as their own task (reconcile never blocks); at most one run per activity at a time (single flight).
6. Continuous loops (ticker watchdog, order poll, news keep-warm) are not activities and stay loops.
7. Every `failed` or `missed` activity logs one CRITICAL carrying the standard alert tags (bucket, activity, state, cause), once per IST day per activity.

## Buckets and activities (target)

| Bucket | Trigger | Day | Activities (needs in brackets) |
|---|---|---|---|
| `day_start` | holiday_refresh_time (05:30) | every_day | `calendar_refresh`; `open_time_load` [calendar_refresh]; `market_status_prime` [open_time_load]; `content_market`; `content_news`; `content_outlook` [content_market, content_news]; `content_digest` (give-up point only) |
| `close_reset` | SESSION_RESET (08:00) | market_day | `prev_close_marker`; `instruments`; `chain_instruments` [instruments]; `pnl_kite` [prev_close_marker]; `entry_baseline` [pnl_kite]; `pnl_dhan` [prev_close_marker]; `pnl_dhan_derive` [pnl_dhan]; `pnl_groww` [prev_close_marker] (when it exists); `tradebook_gap_check` [pnl_kite]; `pnl_sync_done` [pnl_kite, pnl_dhan] |
| `market_open` | NSE open (09:15) | market_day | `ticker_connect`; `expiry_check` (09:20) [ticker_connect]; `agent_auto_release` |
| `equity_close` | NSE close (15:30) | market_day | `nonmcx_close`; `nonmcx_snapshot` [nonmcx_close]; `nav_row` [nonmcx_snapshot] |
| `mcx_close` | MCX close (23:30, DST-aware) | market_day | `mcx_close`; `mcx_snapshot` [mcx_close]; `broker_daily`; `visitor_log` |
| `maintenance` | 02:00 | every_day | `monthly_statement`; `sim_cleanup`; `mcp_audit_cleanup`; the purges; `perf_snapshot`; `perf_purge` |

## Sprints (each sprint ships separately; each deletes the scheduler it replaces)

| Sprint | Scope | Gate / notes |
|---|---|---|
| **S1** | Framework, `day_start` bucket complete (`calendar_refresh`, content activities, stored alert de-dup marker), self-heal + heartbeat wired into startup, deletion of the 05:30 loop/catch-up, `market_startup_catchup`, `_spawn_daily_content_refresh`, literal-hour/05:30 reads (decisions 2, 3, 7) | backend only, ships on its own |
| **S2** | `close_reset` bucket: `prev_close_marker`, instruments, the P&L chain (Kite, baseline, Dhan, derive, gap check, done), deletion of the sync gate/polling, SessionGuard close-reset recovery, the NSE-open tick and the 08:00/08:02 sleepers (decisions 1, 4, 5, 6) | strict (NAV-adjacent): characterisation test first; one change at a time |
| **S3** | `market_open` bucket: ticker connect, expiry check, agent auto-release | backend |
| **S4** | `equity_close` + `mcx_close`: closes, snapshots, NAV row, broker daily, visitor log; SessionGuard b-f deleted | strict; NOT before the 2026-12-29 expiry; decision 6 for these buckets |
| **S5** | `maintenance` bucket (purges incl. the news retention purge, cleanups, perf), the "no wall-clock sleeper outside the registry" ratchet, final doc and DESIGN_GUIDE pass | backend |
| **S6** (frontend, batched) | Admin "Market cycle" card: buckets, activity state, last run, reconcile now | joins the next frontend release |

## Server restart (self-heal)

`lifecycle` start calls `market_cycle.self_heal()` once after the caches are hydrated, then starts the heartbeat. It replaces SessionGuard's per-event recovery blocks (a-f, one wave at a time), the market startup catch-up and the P&L restart-resume. Dev never runs content or sync activities (prod-only flag on the activity, as today).

## Tests (per wave)
Restart at each hour of a market day, a Saturday and a holiday runs exactly the missed activities in dependency order; a failed need blocks dependants and alerts once; weekend/holiday runs no `market_day` bucket; a ratchet test fails when a `_task_*` sleeps to a wall-clock time outside the registry (allow-list only shrinks); reconcile twice runs nothing twice.

## Issue trail
Umbrella issue for this feature; relates to #109 (market cycle audit, the P&L/prev-close defects this removes), #25 (timeline audit), #99 (single cadence module), #101.
