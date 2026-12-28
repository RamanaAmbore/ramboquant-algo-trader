# Market cycle: conflicts and hardcoded values to reconcile

Collected while re-homing schedulers (wave 1). Existing behaviour is kept for each item until the operator picks.

| # | Where | Conflict / literal | Options | Recommended |
|---|---|---|---|---|
| 1 | `background_tasks/session_cycle.py` `_ds_tick_prev_close_fix` vs `_sg_recover_0800-all-open` vs `market_times.SESSION_RESET` | The 30 s tick fires the prev-close marker at `exchange_clock.get_nse_open_time()` (the NSE open for the day, falls back to 08:00), SessionGuard fires at the fixed 08:00. | (a) 08:00 only via `SESSION_RESET`; (b) NSE open | (a): the brief and the pnl gate already treat 08:00 as the close reset |
| 2 | `data_refresh.py` `_do_all`, `market_content.py` `_CONTENT_END_HOUR = 8`, `_dc_market_step` (`hour >= 8`), `_startup_spawn_window_open` | The 08:00 retry hard-stop and the give-up point are the literal hour 8 in three places, not `SESSION_RESET`. | Read `market_times.SESSION_RESET` everywhere | The 0530-all-start tasks already use `SESSION_RESET` as `retry_until` and give-up point |
| 3 | `market_content.py` `_CONTENT_START = (5, 30)` vs `market_times.holiday_refresh_time()` | The content window start is a literal 05:30; the calendar uses the configurable `holiday_refresh_time`. | Use the config reader | `0530-all-start` trigger is `holiday_refresh_time()` |
| 4 | `data_refresh.py:_task_instruments` (08:00) and `_task_chain_instruments` (08:02) | Literal sleep-until times, and they run every day including weekends/holidays (the P&L close reset is market-day only). | Run both only in `0800-all-open` (market day) vs keep every day | Market day only; confirm no weekend consumer needs a fresh dump |
| 5 | `pnl_sync_guard.PNL_SYNC_RESUME_DEADLINE = 22:00` | A literal day-end skip for the P&L sync. | Express as `retry_until` of `pnl_kite` | Keep 22:00 as the task deadline until chosen |
| 6 | `session_cycle._draft_sweep_is_trading_day` (NSE holidays only) vs `exchange_clock.is_trading_day_today` (any segment, incl. MCX evening on equity holidays) | Two market-day definitions. `market_day` stages use the first (same as the retired close reset). | Use the exchange_clock one | Keep the calendar-only NSE check for `0800-all-open` (equity-settlement-driven); decide for later stages |
| 7 | `data_refresh._do_all` | Retries only the still-pending exchanges every 30 min; as a task with `retry_s` a retry re-fetches every exchange (idempotent upsert). | Keep per-exchange pending state | Accept the re-fetch |
| 8 | `market_content._daily_content_refresh_cycle` | News retention purge ran on every pass, also when everything was fresh; as a task it runs with `content_news` only when news is not done. | Separate `news_retention_purge` task | Add it in the maintenance wave |

## Decisions (operator, 2026-12-27: "go with recommendation")

All eight take the recommended pick. Implemented in the sprint named in the last column.

| # | Decision | Sprint |
|---|---|---|
| 1 | The close reset fires at 08:00 only, from `SESSION_RESET`; the NSE-open-time tick is removed | S2 |
| 2 | Every "hour 8" literal (retry hard stop, give-up point, startup window) reads `SESSION_RESET` | S1 |
| 3 | The content window start reads `holiday_refresh_time()`, not the literal 05:30 | S1 |
| 4 | `instruments` and `chain_instruments` run in `0800-all-open` (market days only); a weekend/holiday dump is not refreshed (UNVERIFIED: whether any weekend consumer needs a fresh dump; grep the instrument-cache readers before the S2 merge) | S2 |
| 5 | The 22:00 P&L day-end skip becomes `pnl_kite`'s `retry_until` | S2 |
| 6 | `market_day` uses the calendar-only NSE check for `0800-all-open`; the close stages decide their own in S4 | S2 / S4 |
| 7 | A holiday-refresh retry re-fetches every exchange (idempotent upsert) | S1 |
| 8 | News retention purge becomes its own `0200-all-maint` task | S5 |

Added by the operator's follow-up: failure alerts are de-duplicated with a stored marker (once per IST day per task, restart-safe), not in memory only (S1).

## Revisions after the Fable audit (2026-12-27, decision-by-claude, needs operator review)

- Decision 4 CHANGED: `instruments` / `chain_instruments` stay every day (24 h TTL would expire on weekends and a miss downloads in the request path); they move to `0800-all-open`, not `0800-all-open`.
- Decision 6 CHANGED: the NSE-only day rule is right for `0800-all-open` but wrong for `0800-all-open` (MCX opens 09:00, MCX evening on an NSE holiday) and `2330-mcx-close`; those use `market_day(MCX)` per exchange.
- Decision 1 stands (08:00 only), with the ticker connect moved to `0800-all-open` at the same trigger.
- Reconcile/CLAUDE.md wording: "quota block honoured" on restart vs the code that ignores it once; docs to state the once-per-start retry rule (S1).
- Unverified (S1 to check): whether `is_trading_day` honours weekend `market_special_sessions`; sim/replay drivers, agent-engine `fire_at` and conn-service timers were not audited.
