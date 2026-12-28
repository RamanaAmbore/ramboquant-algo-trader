# Market cycle: the day plan and manual overrides

Status: proposal, 2026-12-27, awaiting operator approval. Requested by the operator: stages stay the same; the tasks in them depend on open, closed or common, decided from the 05:30 calendar and updated on a manual override. Where approved, this replaces the stage-level day rule in market-cycle.md and the framework spec.

## Model
- A stage is only a time slot. All six exist every day.
- Each task declares its day rule: `every_day` (common), `market_open_days` or `market_closed_days`, per exchange (`NSE`, `MCX`, `CDS`, any or all). NSE and MCX open independently.
- The day's task list is not frozen at 05:30. `calendar_refresh` updates the inputs; every 30 s pass recomputes the list from the live calendar. Later stages do not `need` `calendar_refresh`, so a feed outage cannot block the day.
- One resolver returns, per date and exchange: open or closed, open time, close time and the source (default, feed, operator). Day rule and triggers both use it. One verdict per pass.

## Tasks by day type
| Stage | Common (every day) | Open days |
|---|---|---|
| 0530-all-start | calendar_refresh, market_status_report, content_market, content_news, content_outlook, content_digest | none |
| 0800-all-open | instruments, chain_instruments | NSE: prev_close_marker, draft_sweep, the P&L chain; NSE or MCX: ticker_connect, sparkline_warm |
| 1530-nse-close | none | NSE: nonmcx_unsub, nonmcx_snapshot, nav_interim, movers_snapshot, strategy_snapshot |
| 1700-cds-close | none | currency: no tasks yet |
| 2330-mcx-close | nav_final, broker_daily, visitor_log | MCX: mcx_ticker_stop, mcx_snapshot, close_summary, snapshot_health, devolve_backfill |
| 0200-all-maint | all | none |

No closed-days-only task exists today. Day rules of sparkline_warm, strategy_snapshot, snapshot_health and devolve_backfill are not verified; each sprint's characterisation test settles them.

## Override behaviour
| Change | Result |
|---|---|
| Closed to open, before the trigger or inside the window | Open-day tasks run at the trigger or on the next pass; closed-day ones not yet run are skipped |
| Closed to open, after the window | Not run, no alert, reason recorded, unless `late_ok` |
| Open to closed | Not started or awaiting retry: skipped. Running: finishes. Done: stays done |
| Close time moved after the close tasks ran | No automatic rerun; admin reset |

Override precedence, first match wins: dated `exchange_schedule` row (either direction, `is_open=false` honoured; it replaces the gate's defaults, so an exchange it does not list is closed; a closed row also closes every exchange it lists); special session or `market.extra_trading_days`; holiday; weekday default.

## Gaps found in the S1 code and spec
1. FIXED 2026-12-27: a task once `skipped` never ran, because the claim refused that state. `blocked` recovered already in the tested case (parent reset); both states are now claimable.
2. A force-closed dated row with a special session still reads OPEN.
3. `market.extra_trading_days` is ignored.
4. `is_open=false` with times set is read as open.
5. Triggers come from schedule rows only: a weekend special session can be OPEN with no or wrong close time. The trigger is resolved before the day rule, so a missing row on a closed day becomes a false `waiting(calendar)` alert. Close stages need a default time on closed days.
6. A manual `MCX` holiday row does not close MCX (only `MCX_FULL` does).
7. A parent skipped because the market was closed counts as satisfied; after a late opening its child could run without it. Such a parent must become not_applicable.
8. `finalize()` must compare day rules per task; an every-day child of an open-day parent uses `after`.
9. ADMIN_GUIDE force-close example does not match the API (`PUT` without id, gate `ALL`).

An override changes only which tasks the framework picks. Task bodies with their own day checks could still disagree; each sprint removes or aligns them.

## Order
The claim fix is done; then the resolver and per-task day rule, before S2. An S1 deploy with the mode off is unaffected.

## Catch-up (operator, 2026-12-27)
- Missed = what should have run (from the calendar and market status) minus what the run record shows.
- Compared on restart, on a market-status change and on every 30 s pass.
- Only the current market day (05:30 to 05:30), plus yesterday's tasks whose window is still open (closing jobs until 08:00). Older days are ignored.

## Price rules (operator, 2026-12-27; issue #141)
Per market (NSE, MCX) and for every Pulse symbol, held or watched:
1. At the close save the price; overwrite it 15 minutes later.
2. Until 08:00 of the next open day that snapshot is the price. A missing symbol is fetched from the broker and stored, checked symbol by symbol. A late fetch writes price only; a failed or zero price never overwrites a stored one.
3. At 08:00: previous close = stored price, LTP = previous close, day P&L and day change 0.
4. Pre-open: NSE uses the indicative price from 09:00, marked as an estimate; MCX stays flat until 09:00.
5. After the open: live price. Previous close stays the stored snapshot (existing rule, unchanged).
6. Server down for the whole closed period: the broker's previous close, marked `*`. A symbol still missing at 08:00 keeps its last stored price, marked `*` (proposed).
7. Once a market is closed, live ticks for its symbols are ignored until 08:00 of its next open day.

In the market cycle this is one task per market's close stage, complete only when every symbol has a price, retried until 08:00.

## Open
- F&O trading hours from 7 December 2026 (#140): close times must be per segment (cash, F&O, MCX).

## Sprint order (2026-12-27, one mode, no legacy alongside; awaiting approval)
Each step deletes what it replaces; rollback is revert and redeploy. Exit test for every step: characterisation test of the old code first, real bodies with only I/O mocked, restart at every minute including mid-run, then one observed dev run and dev restart.

| Step | Scope | Issue |
|---|---|---|
| 1a | Fix the re-audit defects, remove the mode switch (not deployed alone) | #132 |
| 1b | Cut over calendar refresh and status report | #132 |
| 1c | Cut over content (prod only: relies on characterisation tests) | #132 |
| 2 | One market-status resolver, per-task day rule, manual edits reach every consumer, per-segment hours (#140) | new scope |
| 3 | Price snapshot and restart catch-up (#141); `daily_book.ltp` stays the source for held symbols | #141 |
| 4 | Maintenance | #136 |
| 5 | 08:00 reset | #133 |
| 6 | P&L chain (keeps the 05:30 spawn until here) | #138 |
| 7 | Session open | #134 |
| 8 | Equity and MCX closes, one snapshot writer | #139, #135 |
| 9 | Admin card | #137 |

Found by re-audit: the framework reads `exchange_schedule`, while `quote.py`'s closed check reads YAML hours, holidays and special sessions. A manual edit must reach both (step 2 test matrix: edit path by consumer).
