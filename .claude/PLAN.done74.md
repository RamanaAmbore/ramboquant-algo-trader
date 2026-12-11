# Plan: Kite Console P&L sync — bounded same-day retry + NAV re-trigger on success

## Task
Audit finding (this session): `_daily_pnl_sync_cycle()` fires the Kite Console P&L/tradebook/ledger
sync (`scripts/kite_console_pnl_sync.py --mode sync`) exactly ONCE per day, at 05:30 IST
(`background.py:_hr_run_once`). If it fails — the chronic 00:01-00:40 UTC navigation-timeout pattern
investigated this week, suspected but not yet proven to be Kite Console backend degradation during
that specific window — there is no retry until tomorrow's 05:30 IST run. Operator wants: on failure,
retry up to 5 times, 30 minutes apart, same calendar day only (same shape as the existing
holiday-calendar refresh retry at `background.py:_do_all()` — reuse that pattern, don't invent a new
one). Once the Kite step succeeds (first try or a retry), trigger a fresh NAV snapshot so the NAV
grid's `cumulative_realized_pnl` figure (and any other `broker_pnl_history`-derived informational
field in `nav_daily`) reflects the just-synced data, in case the regular 16:00 IST NAV compute already
ran before the sync (first attempt or a late-succeeding retry) finished that day.

Scoped to the Kite Console step only. Dhan's sync (`scripts/dhan_pnl_sync.py`) already runs reliably,
unconditionally, with its own separate "no expiry gate" design (per CLAUDE.md) — not touched.
`entry_baseline_reconcile` and the Dhan steps continue to run once per overall cycle invocation (not
re-run on every Kite retry attempt) — they don't depend on retry timing and re-running them 5x would
be wasteful; `entry_baseline_reconcile` already gates itself on the MTD "synced through" marker being
present, so it naturally no-ops correctly whether the Kite step succeeded or not yet.

Confirmed design facts (read this week, not assumed):
- `write_nav_snapshot()` is ALREADY idempotent/safe to re-call mid-day — its own docstring's
  documented use case is literally "operator triggers a recompute mid-day after an outage clears."
  It upserts the existing `nav_daily` row for `target_date` (default: today), gates only on
  `understated` (skip unless `force=True`), and never regresses an already-good row. Calling it
  unforced after a successful retry is safe and matches this documented precedent exactly.
- `_task_nav_compute` writes `nav_daily` once per day at 16:00 IST (30 min after NSE close). If the
  Kite sync only succeeds on a LATER retry (e.g. 07:30-09:30 IST window for 5×30min from a 05:30
  first failure), that's still comfortably before 16:00 IST, so this scenario is usually a non-issue
  in practice — but the explicit re-trigger closes the gap for the case where it isn't (sync still
  failing past 16:00, or a manual same-day re-run later).
- PerformancePage's own "Historical Performance" grid (`fetchHistoryPnlByAccountMonth` →
  `get_pnl_by_account_month()`) is a plain live DB query with NO caching layer anywhere in the stack —
  it is ALREADY always fresh the moment `broker_pnl_history` rows land, with no trigger needed. The
  NAV-snapshot re-trigger below is specifically for the ONCE-PER-DAY `nav_daily` table, not this grid.

## Agents
- backend: In `backend/api/background.py`:
  1. Change `_run_pnl_sync_step()` to return `bool` (True on `returncode == 0`, False on timeout/
     launch-failure/non-zero-exit) — currently returns nothing, callers discard the result.
  2. In `_daily_pnl_sync_cycle()`, wrap the Kite step in a bounded retry loop: on failure, sleep 30
     minutes (`asyncio.sleep(30 * 60)`) and retry, up to 5 total attempts, with a same-IST-calendar-day
     hard-stop gate (reuse `_do_all()`'s own `now_ist.hour >= 8`-style check, adapted — stop retrying
     once IST midnight rolls over into a new day, not a fixed hour, since this job's own window spans
     past midnight UTC). On final exhaustion, the existing per-attempt CRITICAL log (inside
     `_run_pnl_sync_step`) already alerts each time, so no new alert plumbing is needed — but add one
     final summary log line distinguishing "gave up after 5 attempts" from "succeeded on attempt N."
  3. On the Kite step's eventual success (first try or a retry), call
     `backend.api.algo.nav.write_nav_snapshot()` (unforced, default `target_date`) in a try/except that
     logs a warning and never raises — a NAV-recompute failure must never mask the sync's own success
     or crash the rest of `_daily_pnl_sync_cycle()`. Skip this call entirely if all 5 attempts are
     exhausted (nothing new was synced, nothing to re-snapshot).
  4. Leave `entry_baseline_reconcile` and the two Dhan steps exactly where they are today in the
     function (after the Kite retry loop concludes, success or exhaustion) — not re-run per retry.
- backend-test: pytest coverage in `backend/tests/` for:
  - `_run_pnl_sync_step` now returns the correct bool for: success, non-zero exit, timeout, launch
    failure.
  - The retry loop: succeeds on attempt 1 (no sleep, no retry); fails attempts 1-3 then succeeds on
    attempt 4 (3 sleeps, NAV re-trigger fires once, after attempt 4); fails all 5 (4 sleeps between
    attempts, NAV re-trigger never called, final exhaustion log present).
  - The same-day cutoff: a retry due to fire after IST midnight does not fire (stops for the day,
    picks back up at tomorrow's regular 05:30 IST run instead of retrying into a new day).
  - `write_nav_snapshot()` raising inside the post-success hook is caught and logged, never propagates.
- doc: Update CLAUDE.md's "Daily MTD (month-to-date) refresh" entry (and/or add a new dated entry) to
  describe the retry behavior and the NAV re-trigger, cross-referencing the existing "Kite Console MTD
  marker stalled" entry so a future reader doesn't think the chronic-failure investigation is still
  open-ended with no mitigation.

## Tests
- pytest: yes
- svelte-check: no (backend-only change)
- playwright: no

## Commit message
feat(pnl-sync): bounded 5x/30min same-day retry for the Kite Console sync step; re-trigger a NAV snapshot on success

## Done when
- A failing Kite Console sync step automatically retries up to 5 times, 30 minutes apart, never
  crossing into the next IST calendar day.
- A successful sync (whichever attempt) triggers exactly one NAV re-snapshot for today via the
  existing idempotent `write_nav_snapshot()`, so `nav_daily`'s informational `cumulative_realized_pnl`
  reflects the fresh data even if the regular 16:00 IST compute already ran earlier.
- Exhausting all 5 attempts never calls the NAV re-trigger and behaves exactly as today (CRITICAL
  alerts already in place, next real attempt is tomorrow's 05:30 IST run).
- Dhan steps and `entry_baseline_reconcile` are unaffected — still run once per cycle invocation,
  same ordering as today.
