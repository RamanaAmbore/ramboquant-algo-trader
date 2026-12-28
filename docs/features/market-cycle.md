# Market cycle: stages, tasks and one restart reconcile

Status: design agreed with the operator 2026-12-27. Branch `feature/market-cycle`. Tracking issue: see "Issue trail".


Words: cycle > stage > task. Stage names are fixed labels (`<usual time>-<market>-<event>`); the run time comes from the stage's `at` and the calendar, so a name is never parsed. `catchup` values, declaration and layout as built: [market-cycle-framework.md](market-cycle-framework.md) section L.

## Standard terminology (use these words in code, logs, alerts, docs and issues)

| Term | Meaning |
|---|---|
| **Market cycle** | The ordered calendar of one market day of one country: every stage, in trigger order. One registry per ISO 3166-1 alpha-2 code with its time zone and calendar (only `IN` today; framework section N). Not the same thing as an *expiry close cycle* (cycle 1 / cycle 2 of the expiry agent), which stays as named. |
| **Stage** | A named time trigger in the market cycle. A stage has a `key`, a `trigger` (the IST time for a given date, read from the exchange-schedule SSOT, never a literal), a `day_condition` (`every_day` or `market_day`) and a `window_end` (after it, a task that never ran is `missed`, alerted, and not run late unless it says `late_ok`). |
| **Task** | One unit of work assigned to exactly one stage. It has a `key`, `needs` (tasks, same or earlier stage, that must be done first), `done(day)` (reads the existing done marker, no new state), `run(day)` (the existing function, unchanged), and an optional `retry` policy and `deadline`. |
| **Task state** | `pending` (stage not yet due), `waiting` (a need is not done), `running`, `done`, `failed`, `skipped` (day condition false, e.g. weekend/holiday for a `market_day` stage), `missed` (past `window_end`, never ran). |
| **Reconcile** | The single pass that decides what to run: for the current session day, every stage whose trigger has passed, run each task that is not `done`, in dependency order. |
| **Self-heal** | Reconcile executed once at server start. It is the same function as the live tick, so a restart at any hour runs exactly the tasks that have not run. |
| **Heartbeat** | The 30 s tick that calls reconcile. |

Rules:
1. **A new task is added to a stage** (one declaration). Nothing else schedules work: no `sleep until HH:MM`, no own marker/recovery logic, no own catch-up, no gate that polls another task's marker.
2. A stage's trigger and day condition are declared once. A `market_day` stage never runs on a weekend or holiday (this replaces every per-task calendar check).
3. Dependencies are `needs`, not time offsets. A failed need blocks its dependants (`waiting`, alerted once); independent tasks in the same stage still run.
4. Idempotency is the task's own `done(day)`; reconcile may be called any number of times.
5. Long tasks run as their own task (reconcile never blocks); at most one run per task at a time (single flight).
6. Continuous loops (ticker watchdog, order poll, news keep-warm) are not tasks and stay loops.
7. Every `failed` or `missed` task logs one CRITICAL carrying the standard alert tags (stage, task, state, cause), once per IST day per task.

## Stages and tasks (target, revised after the 2026-12-27 Fable audit)

Day rule is per exchange where it matters: `market_day(NSE)`, `market_day(MCX)`, `market_day(CDS)` (currency: weekdays 09:00-17:00; `hours` gives open and close) (incl. an MCX evening on an NSE holiday and special sessions), or `every_day`. All triggers and windows are absolute IST datetimes for a `cycle_date`; reconcile evaluates today and yesterday (MCX closes after midnight in winter).

| Stage | Trigger | Day | Tasks (needs in brackets; `after` = runs when the need is terminal, done or failed) |
|---|---|---|---|
| `0530-all-start` | holiday_refresh_time (05:30) | every_day | `calendar_refresh` (holiday fetch, open-time load, MCX DST close sync, special-sessions warm, token refresh, status prime); `market_status_report` (05:35 to the earliest segment open, strict window, never late); `content_market`; `content_news`; `content_outlook` [content_market, content_news]; `content_digest` (give-up point only) |
| `0800-all-open` | SESSION_RESET (08:00); SESSION_RESET | market_day(NSE); market_day per exchange | `prev_close_marker`; `draft_sweep` [prev_close_marker]; then the P&L chain (sprint S4): `pnl_kite` [prev_close_marker]; `entry_baseline` [pnl_kite]; `pnl_dhan` [prev_close_marker]; `pnl_dhan_derive` [pnl_dhan]; `tradebook_gap_check` AFTER pnl_kite; `pnl_sync_done` AFTER pnl_kite, pnl_dhan (the staleness CRITICAL must fire when Kite failed); `ticker_connect` (per-exchange verdict, MCX 09:00 included); `sparkline_warm`; `instruments` and `chain_instruments` stay EVERY DAY (24 h cache TTL would expire on a weekend and a miss downloads in the request path); the T+120 s / T+10 s startup hydration stays separate and staggered (double-NFO OOM guard). The dead `expiry_check` log line is deleted; `agent_auto_release` stays a loop |
| `1530-nse-close` | NSE close (15:30) | market_day(NSE) | `nonmcx_unsub`; `nonmcx_snapshot` [nonmcx_unsub]; `nav_interim`; `movers_snapshot`; `strategy_snapshot` |
| `1700-cds-close` | currency close from the calendar (17:00; date row or special session moves it) | `cds_open` | declared, no tasks yet |
| `2330-mcx-close` | MCX close (23:30 DST-aware, absolute datetime, may cross midnight) | market_day(MCX) | `mcx_ticker_stop`; `mcx_snapshot` [mcx_ticker_stop]; `nav_final` [mcx_snapshot] (MCX-settle anchored, not equity); `close_summary`; `snapshot_health`; `devolve_backfill`; `broker_daily`; `visitor_log` |
| `0200-all-maint` | 02:00 | every_day | `monthly_statement`; the real order 02:30-04:05: `hedge_proxy_regression`, `app_messages_prune`, `sim_cleanup`, `mcp_audit_cleanup`, the five purges, `news_retention_purge`, `perf_snapshot`, `perf_purge`. As built (#136): independent tasks, plus `purge_sparkline_rows` and `market_cycle_prune`; framework section O |

Single snapshot writer (decision required in S7): `market_lifecycle` (`algo/market_lifecycle_handlers.py`) and SessionGuard both write `daily_book` / NAV; exactly one owner remains.

Stay as loops (rule 6): performance + agent engine, expiry watch, agent auto-release, order poll, open-order watchdog, trade-fill poll, ticker watchdog, news keep-warm, closed-hours refresh, deploy-sync check, paper tick, warm backfill, chase recovery. Outside the API process and out of the cycle: conn-service token pre-warm and the launchd jobs (only the Claude publish gate touches `content_market`).

## Framework requirements (from the audit; all in S1 before any strict stage)
1. Absolute-datetime triggers and windows, `cycle_date` keyed state, reconcile of today and yesterday.
2. Durable attempts and terminal state per task per cycle_date (`max_attempts`); a restart never re-runs a terminally failed task (no repeated Kite console login per deploy).
3. Per-task run timeout; per-task window, `late_ok` default False; strict tasks never run late.
4. Alert once, at the root cause, only on a TERMINAL failed need; dependants are "blocked by <root>" without their own CRITICAL.
5. `unknown_blocks`: an unreadable marker blocks sends and snapshots instead of running them.
6. `not_applicable_now` outcome (quota-blocked, Claude gate): neither done nor failed, no alert.
7. Retry interval counts from the end of the previous attempt; self-heal staggers starts (concurrency cap, broker-ready gate) and honours the engine-idle gate where the old task did.
8. A SKIPPED need (dev, prod_only) never leaves dependants waiting; one `market_day` function, no silent fail-open; heartbeat supervisor restart never re-enters self-heal.
9. `done()` for P&L sync markers reads the database fresh (subprocess-written, "synced through" dates), never the per-process settings cache.

## Sprints (revised; each sprint ships separately and deletes the scheduler it replaces)

| Sprint | Issue | Scope | Gate / notes |
|---|---|---|---|
| **S1** | #132 | Framework with all requirements above, `0530-all-start` stage complete (incl. `market_status_report`), stored alert de-dup, self-heal + heartbeat wired into startup, deletion of the 05:30 loop/catch-up, `market_startup_catchup`, content spawn | backend; ships alone |
| **S2** | #136 | `0200-all-maint` stage (lowest risk, proves the framework), the "no wall-clock sleeper outside the registry" ratchet | backend |
| **S3** | #133 | `0800-all-open` part a: `prev_close_marker`, `draft_sweep`; delete the NSE-open tick and SessionGuard (a) | backend |
| **S4** | new | `0800-all-open` part b: the P&L chain (strict, NAV-adjacent) after the S1 framework fixes and fresh-DB `done()`; delete the sync gate | strict; characterisation test first |
| **S5** | #134 | `0800-all-open`: `ticker_connect`, `sparkline_warm`, instruments daily; delete the dead expiry-check log task | backend |
| **S6** | new | `1530-nse-close` / `2330-mcx-close` part a: unsub, ticker stop, broker daily, visitor log | not before 2026-12-29 |
| **S7** | #135 | closes part b (strict): snapshots, `nav_interim`, `nav_final`, `close_summary`, `devolve_backfill`; single snapshot-writer decision incl. `market_lifecycle`; delete SessionGuard b-f | strict; not before 2026-12-29 |
| **S8** | #137 | Admin Market cycle card (frontend, batched) | joins the next frontend release |

Added tests per sprint: restart at 23:50, 00:05 and 01:59 in winter; NSE holiday with an MCX evening session; restart after a terminal failure runs nothing; hung run times out; subprocess-written marker; two reconciles racing a long run.

## Server restart (self-heal)

`lifecycle` start calls `market_cycle.self_heal()` once after the caches are hydrated, then starts the heartbeat. It replaces SessionGuard's per-event recovery blocks (a-f, one wave at a time), the market startup catch-up and the P&L restart-resume. Dev never runs content or sync tasks (prod-only flag on the task, as today).

## Tests (per wave)
Restart at each hour of a market day, a Saturday and a holiday runs exactly the missed tasks in dependency order; a failed need blocks dependants and alerts once; weekend/holiday runs no `market_day` stage; a ratchet test fails when a `_task_*` sleeps to a wall-clock time outside the registry (allow-list only shrinks); reconcile twice runs nothing twice.

## Issue trail
Umbrella issue for this feature; relates to #109 (market cycle audit, the P&L/prev-close defects this removes), #25 (timeline audit), #99 (single cadence module), #101.
