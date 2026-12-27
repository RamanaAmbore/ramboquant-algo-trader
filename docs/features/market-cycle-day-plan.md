# Market cycle: the day plan and manual overrides

Status: proposal, 2026-12-27, awaiting operator approval. Requested by the operator: buckets stay the same; the activities in them depend on open, closed or common, decided from the 05:30 calendar and updated on a manual override. Where approved, this replaces the bucket-level day rule in market-cycle.md and the framework spec.

## Model
- A bucket is only a time slot. All six exist every day.
- Each activity declares its day rule: `every_day` (common), `market_open_days` or `market_closed_days`, per exchange (`NSE`, `MCX`, any or all). NSE and MCX open independently.
- The day's activity list is not frozen at 05:30. `calendar_refresh` updates the inputs; every 30 s pass recomputes the list from the live calendar. Later buckets do not `need` `calendar_refresh`, so a feed outage cannot block the day.
- One resolver returns, per date and exchange: open or closed, open time, close time and the source (default, feed, operator). Day rule and triggers both use it. One verdict per pass.

## Activities by day type
| Bucket | Common (every day) | Open days |
|---|---|---|
| day_start | calendar_refresh, market_status_report, content_market, content_news, content_outlook, content_digest | none |
| close_reset | none | NSE: prev_close_marker, draft_sweep, the P&L chain |
| session_open | instruments, chain_instruments | NSE or MCX: ticker_connect, sparkline_warm |
| equity_close | none | NSE: nonmcx_unsub, nonmcx_snapshot, nav_interim, movers_snapshot, strategy_snapshot |
| mcx_close | nav_final, broker_daily, visitor_log | MCX: mcx_ticker_stop, mcx_snapshot, close_summary, snapshot_health, devolve_backfill |
| maintenance | all | none |

No closed-days-only activity exists today. Day rules of sparkline_warm, strategy_snapshot, snapshot_health and devolve_backfill are not verified; each sprint's characterisation test settles them.

## Override behaviour
| Change | Result |
|---|---|
| Closed to open, before the trigger or inside the window | Open-day activities run at the trigger or on the next pass; closed-day ones not yet run are skipped |
| Closed to open, after the window | Not run, no alert, reason recorded, unless `late_ok` |
| Open to closed | Not started or awaiting retry: skipped. Running: finishes. Done: stays done |
| Close time moved after the close activities ran | No automatic rerun; admin reset |

Override precedence, first match wins: dated `exchange_schedule` row (either direction, `is_open=false` honoured, must cover the exchange); special session or `market.extra_trading_days`; holiday; weekday default.

## Gaps found in the S1 code and spec
1. Reproduced: an activity once `skipped` never runs, because the claim accepts only pending, waiting and not_applicable. By code reading the same holds for `blocked`, so resetting a failed parent does not release its child. Breaks spec B.3.
2. A force-closed dated row with a special session still reads OPEN.
3. `market.extra_trading_days` is ignored.
4. `is_open=false` with times set is read as open.
5. Triggers come from schedule rows only: a weekend special session can be OPEN with no or wrong close time. The trigger is resolved before the day rule, so a missing row on a closed day becomes a false `waiting(calendar)` alert. Close buckets need a default time on closed days.
6. A manual `MCX` holiday row does not close MCX (only `MCX_FULL` does).
7. A parent skipped because the market was closed counts as satisfied; after a late opening its child could run without it. Such a parent must become not_applicable.
8. `finalize()` must compare day rules per activity; an every-day child of an open-day parent uses `after`.
9. ADMIN_GUIDE force-close example does not match the API (`PUT` without id, gate `ALL`).

An override changes only which activities the framework picks. Activity bodies with their own day checks could still disagree; each sprint removes or aligns them.

## Order
Claim fix and tests, then the resolver and per-activity day rule, before S2. An S1 deploy with the mode off is unaffected.
