# Market-day timeline, open/closed-day behaviour, restart impact and idempotency

Point-in-time audit, 2026-12-23. **Read-only code review: nothing was run and no server was touched.**
Statements cite `file:line` as found in the code at `workshop` head `6ce78df66` (v3.0.0 plus unpushed work); some cite only a range or a function name, and `~` marks an approximate line. A second reviewer cross-checked the document against the code on 2026-12-23 (HEAD `dbc04d40a`, no code change since `6ce78df66`) and its corrections are applied below.
Anything the reviewers could not confirm is marked **unclear** and is turned into a checklist item in A.4; areas nobody read are listed in F.7. All times are IST unless
stated. 2026-12-23 is a US-winter date, so MCX non-agri closes at **23:55** (US summer: **23:30**).

Purpose: a review document for hunting defects around scheduled events, market open/close days, server restarts and
idempotency. **Start with Part A**: it holds one register of every gap found (the old per-section defect lists are merged into it and kept verbatim in Part F). Parts B-E are the reference material the register points to.

Path shorthand: `bt/` = `backend/api/background_tasks/`, `bg.py` = `backend/api/background.py`,
`settings.py` = `backend/shared/helpers/settings.py`, `sc.py` = `backend/api/background_tasks/session_cycle.py`,
`post_market_markers.py` = `backend/api/helpers/post_market_markers.py` (not under `bt/`), `visitor_report.py` = `backend/scripts/visitor_report.py`, `b/` = `backend/`.

Section labels use dots (B.1, C.3.4) so they are not confused with old defect IDs (C3, D5, ...). Old IDs are mapped to GAP ids in the crosswalk after the register; in Parts B-E they appear as `GAP-nn (old D6)`.

| Part | What it holds |
|---|---|
| A | Start here: how to read, the 10 things that matter, the unified gap register, the old-ID crosswalk, the runtime checklist, terms |
| B | The market day explained: config, calendars, boot, timeline, tasks, segments, holidays |
| C | Prices at close: close/settlement timelines, pipeline, what if the close is not updated, snapshot inventory |
| D | When the server is down or restarts |
| E | Writes and manual actions |
| F | Appendix: old defect lists kept verbatim, not-reviewed lists |

---

## Part A - Start here

*In plain words: this part tells you what is wrong, how bad it is, how to confirm it and what to do. Everything else is evidence.*

### A.1 How to read this document

1. Read A.2, then scan the register (A.3): one row per gap, ordered by severity then money impact. Gap ids are stable and not sequential in the table.
2. Follow the "Details" column to Parts B-E for the evidence (tables and `file:line` citations are unchanged from the original review except where the cross-check corrected them).
3. The crosswalk after the register maps every old ID (D#, G#, C#, P#, M#, s9 #, 14b #, CF#) to its GAP id; Part F keeps the old lists verbatim.
4. Confidence: Code-verified = read in code; Needs runtime check = depends on live data/logs (see A.4); Exchange-rule assumption = depends on how the exchange behaves, not provable from the repo.
5. Severity: Critical = can silently persist or display a wrong money figure (NAV, Day P&L, prev_close, daily_book, deleted rows) or double-send/double-order; High = wrong figure for a bounded period or a missed key job; Medium/Low otherwise. Severities are the sources' unless a row states a change and why.

**Recommended reading order for a first-time reviewer:** A.2, then the Terms table, then the register's Critical and High rows only, then C.3.1 (central facts) and B.2.2 (the two calendars), then D.3 (per-write matrix), then E.2.3 (manual triggers), then A.4. Treat B.1, B.3-B.7, C.4, D.1, E.1 and all of F as lookup only.

**Terms**

| Term | Meaning |
|---|---|
| Session date vs calendar date | Session date shifts the day boundary to 08:00 IST (`session_date_of`); `daily_book` uses it. Several other tables use the plain calendar date (GAP-21). |
| D / D+1 | D is a trading session day and D+1 the next one; a post-midnight winter MCX write belongs to D by session date but carries calendar date D+1. |
| EOD snapshot | The end-of-day `daily_book` batch of holdings/positions written at close, whose `ltp` becomes the next day's prev_close. |
| Settled | A rewrite at close + 15 min (`close_settled`, `settled=True`); it only means the code ran, not that the exchange confirmed a price. |
| Sentinel | In-memory per-process flag that a once-per-day snapshot or tick already fired. |
| Marker | A `task_markers` row (in the `settings` table) recording that a once-per-day job is done; read through a per-process cache. |
| pcf | The prev-close-fix job and its marker `prev_close_fix_date` (`_pcf_*` functions): the 08:00 job that sets today's `prev_close`. |
| CF1-CF6 | The six central facts in C.3.1 that decide every close-price scenario. |
| BHAV / DSP | BHAV = the exchange's end-of-day price file; DSP = MCX daily settlement price. The code never fetches either (GAP-18). |
| LKG | Last-known-good cache: the last good value kept and served when a fresh fetch fails or the market is closed. |
| Understated | A NAV compute where a leg (for example MCX) is missing or stale; the write is skipped or carried forward instead of written clean. |
| Forced write | A NAV write allowed past the understated skip once the force time (target + grace) has passed. |
| Interim NAV | The `nav_daily` row written at the `nse:close` event (about 15:31) before the MCX session ends. |
| SessionGuard | The restart catch-up logic that re-runs a missed close snapshot or prev-close reset. |
| Lifecycle close | The `<exchange>:close` event the 30 s market-lifecycle poll fires when an exchange goes from open to closed. |
| `open_pending` | State a restart restores when the audit table shows an `open` with no `close`; the next poll then fires `close` late (GAP-01). |
| Probe | The 30 s check that fires the `exchange_schedule` gate snapshot at its derived time (close + 15 min unless set). |
| Gate / NON-MCX | A gate is a group of exchanges sharing one `exchange_schedule` row. `NON-MCX` is the gate [NSE, BSE, NFO, BFO, CDS]; `MCX` is [MCX]. BCD and NCO are in no gate. |
| YAML calendar | The system made of the YAML `market_segments`, `market_holidays`, `market_special_sessions`, `market.extra_trading_days` and a Kite probe (`is_market_open()`); drives lifecycle, order gates, agents and `/api/market/status`. |
| Schedule calendar | The DB table `exchange_schedule` read through `exchange_clock.py`; drives the snapshot triggers, unsubscribe, MCX ticker stop, `closed_hours_or_broker` and the prev-close fix. The two calendars are not synced (B.2). |
| `pending_open` pin | Holding `last_price = prev_close` for a segment until it genuinely opens. |
| HELD | An order staged and held for operator or agent release instead of going to the broker (hold categories such as `EXPIRY_CLOSE`). |
| conn-service / cutover / direct mode | conn-service is the separate process `ramboq_conn` that owns broker sessions and the ticker; cutover is switching the API to use it; direct mode is the API holding sessions and the ticker itself. |
| Tier 1-4 | The holiday-set tiers: in-process store (Tier 1), `_HOLIDAY_CACHE` (Tier 2), the `market_holidays` table, the NSE feed. |
| Latch | An in-memory record that an alert or breach already fired, so it is not repeated until the cooldown or reset. |
| winter / summer | US-winter (no US DST) when MCX non-agri closes 23:55, so the close-plus-15 snapshot crosses midnight; summer closes 23:30. |
| MEM vs DB | Memory-only state is lost on restart; DB state survives. |
| (U) | Unclear or conditional: the code does not prove it. |
| prev_close / Day P&L | prev_close = previous session's settlement LTP (frozen to next 08:00). Day P&L = (ltp - prev_close) x qty. |

### A.2 The 10 things that matter most

1. **Closing price can be silently wrong.** The 08:00 prev-close job does nothing (proven in code) and still marks itself done after failures; yesterday's close is whatever the broker's last price was at close + 15, frozen at first insert; no exchange-published close is ever used. Day P&L rests on that price. (GAP-02, GAP-10, GAP-18, GAP-59; Part C)
2. **A missed close snapshot is invisible and inherited.** Failures are swallowed and reported as success, there is no detector, and the next day's live prev_close reaches back unbounded, so Day P&L can cover two or more sessions. (GAP-03, GAP-05, GAP-20; C.3)
3. **Real position rows can be deleted.** An ambiguous broker reply is treated as 'confirmed empty' and the prune removes the account's rows, irreversibly. (GAP-04, GAP-72; E.1)
4. **A restart can rewrite finished numbers.** If the server is down across a market close and restarts before the next open, it replays the close then, overwriting the final end-of-day rows with whatever the broker shows at that hour. (GAP-01, GAP-09, GAP-12; D.3)
5. **NAV can end the day on a wrong or interim figure, or lose the day.** The winter close window is about one minute wide, admin compute overwrites the EOD row, and a missed close batch feeds NAV with the previous session's prices. (GAP-07, GAP-06, GAP-61, GAP-62; D.3, C.3)
6. **The admin snapshot button is dangerous and the ticket can double-order.** The snapshot has no trading-day or past-date guard and can prune rows; a manual P&L CLI sync can double-count realised profit into NAV; a double click on the order ticket can place two orders. (GAP-08, GAP-22, GAP-23; C.3.4, E.2.3)
7. **Two calendars never sync.** A holiday known to one is invisible to the other, so on a weekday holiday the snapshot, unsubscribe and prev-close jobs still run; manual holiday and special-session edits are ignored or lost until restart, and the operator cannot edit a schedule row through the API (PUT/DELETE return 500). (GAP-14, GAP-26, GAP-27, GAP-43; B.2, E.2.1)
8. **Strategy snapshot is rewritten after every restart** from live marks, including weekends. (GAP-13; D.3)
9. **Deploys land in market hours.** No deferral exists, which triggers the lost close summary, NAV window and forced re-login problems. (GAP-16, GAP-19, GAP-37; D.1)
10. **Currency (CDS/BCD) timing is wrong in places.** CDS closes at 17:00 but is treated as closed at 15:30; BCD/NCO sit in no schedule gate and never get an EOD `ltp`. (GAP-17, GAP-29, GAP-74; C.1)

### A.3 Unified gap register

*This table answers: which gaps exist, how severe, how sure, how to confirm each and what to do. 89 rows, grouped by severity (Critical 9, High 22, Medium 26, Low 32). Gap ids are stable; rows added by the 2026-12-23 cross-check or split out of bundled rows use ids GAP-59 to GAP-78; GAP-79 to GAP-90 come from the 2026-12-24 sweep for hard-coded market-hour literals (#25 OBS-01). GAP-46 was deleted (not a gap, see the table after the crosswalk).*

| Gap ID | Severity | Area | What goes wrong | Money or data impact | Confidence | How to confirm | Next action | Details |
|---|---|---|---|---|---|---|---|---|
| GAP-01 | Critical | Snapshots | If the server is down across a market close and restarts before the next open, it replays the close then, overwriting the final end-of-day rows with whatever the broker shows at that hour. | Overwrites settled `ltp`/`total_pnl`/`settled` in `daily_book`, moves `captured_at`, writes a `nav_daily` row dated today (for example at 07:00), re-runs movers. The replay passes `market_open=True`, so the orphan prune also runs on a late fetch (GAP-72). No lost audit row is needed (26 h lookback replay is by design); a lost row is one more way in. | Code-verified (`market_lifecycle.py:402,432-457,473-474`; `market_lifecycle_handlers.py:71,120`; `nav.py:1413`) | Read `market_lifecycle.py:432-457`; or A.4 #8 (dev: restart at 07:00 after a close and compare `daily_book.captured_at` and `nav_daily`) | Pass `market_open=False` on replay; skip the replay if a settled row exists; give NAV the session date. | D.3, D.1, E.1, B.6 |
| GAP-03 | Critical | Snapshots | When the broker or conn-service fails, the close snapshot writes nothing, reports no error and marks the day done, so nothing retries. | A close batch can be silently missing for a session, which feeds every prev_close, Day P&L and NAV gap. With conn-service fully down and no loaded accounts the probe path does return `errors=["No loaded broker accounts"]` and retries (`daily_snapshot.py:871-874`); the lifecycle path ignores errors (`market_lifecycle_handlers.py:69-85`); a raised exception sets the sentinel on purpose (`session_cycle.py:161-163`). | Code-verified for the mechanism (`daily_snapshot_fetch.py:15-26,200,223-224`; `session_cycle.py:146-163`); the conn-down example is only partly right | Read `daily_snapshot_fetch.py:15-26,223-224`; or break the broker at 15:45 on dev and check 0 rows with `errors=[]` | Return per-account errors from the fetch; treat 0 rows for an account holding symbols as failure and do not set the sentinel; alert if no batch exists for the session date by 16:15 NSE / 00:30 MCX. | C.3 (CF6), F.4 |
| GAP-04 | Critical | Snapshots | A broker reply that is None, `{}` or has no `net` is turned into an empty position list, so the orphan prune deletes that account's real position rows. | Irreversible deletion of `daily_book` positions rows for the day. The 15:45 and 23:45 probe also runs with `market_open=True` (`session_cycle.py:45,104`), so the prune is reachable outside a replay. | Code-verified (`daily_snapshot_fetch.py:221-222`; `daily_snapshot.py:768-783`, prune `:370`); whether any adapter returns None or `{}` instead of raising is not checked | Check adapters and `remote_broker._call` (A.4 #11); read `daily_snapshot.py:768-783` | Treat an ambiguous reply as an error, not an empty list; run the prune only for a confirmed-empty reply. | E.1, F.5 |
| GAP-05 | Critical | Closing price | If one session's close batch is missing, live prev_close reaches back to an older session because the lookup has no lower date bound, so live Day P&L covers two or more sessions of price move. | Inflated Day P&L in positions, holdings, NavStrip, Pulse and loss-guard agents until the next close lands. | Code-verified (`positions_snapshot_close.py:241-248`; `holdings.py:466-474`) | Read those lines; dev: delete D's batch rows and load positions on D+1 in market hours | Cap the lookback to the last trading session and flag 'baseline stale' instead of using it silently. | C.3 (CF1, multi-day inheritance) |
| GAP-06 | Critical | NAV | If the close batch is missing, `nav_daily` for the day is written from the previous session's batch with no age check. | A wrong NAV row is persisted (feeds investor units). | Code-verified (`nav.py:632-679`, no age test) | Read `nav.py:632-679`; dev: skip a close and let the NAV job run | Check the holdings batch age against the session date in `write_nav_snapshot`; refuse or tag the row; recompute NAV after the batch is fixed. | C.3 |
| GAP-07 | Critical | NAV | In winter the NAV target is clamped to 23:59 (about one minute wide, first attempt forced) with no catch-up after midnight, so a restart around the close loses the day or misdates it. | `nav_daily` holds a wrong, wrong-dated or missing figure until a manual compute. With an understated leg the forced write is skipped because the 15:31 interim row exists, so the interim figure stays as the day's NAV (also GAP-62). | Code-verified (`post_market.py:732-733,819,822-829`; loop `:1196`) | A.4 #7 (dev: restart the API at 23:44:30 for 2 minutes) | Let the winter NAV target run past midnight under the session date, or add a catch-up after midnight. | D.3, E.1, F.2 |
| GAP-08 | Critical | Manual action | The admin snapshot button has no trading-day or past-date guard and turns `market_open` on by itself, so it can write rows under a non-trading or past date and prune that date's rows. | Day P&L baseline collapses to zero (per the code's own docstring); real rows deleted. A past date fetches today's live book (`daily_snapshot_fetch.py:184-186`). | Code-verified (`admin.py:1205-1239`) | Dev: POST `{"date":"<past>","market_open":true}` after taking a position and diff `daily_book` for that date | Add a trading-day guard and a session-date target with explicit `captured_at`, or document the SQL repair. | C.3.4, E.2.3 |
| GAP-09 | Critical | Snapshots | Several jobs write the same `daily_book` key within minutes and the last writer wins on `ltp`, the `settled` flag, `total_pnl` and `captured_at`. | Wrong `total_pnl` baselines and a reset `settled` flag; a non-settled write clears the settled flag. | Code-verified (`daily_snapshot.py:276-293`; `market_lifecycle_handlers.py:192-194`) | Read `daily_snapshot.py:276-293` | Compare before overwrite so a settled value is never replaced by a less final one; store both LTP and Kite `close_price` and flag a difference. | D.3, E.1, F.5 |
| GAP-23 | Critical | Orders | Double-clicking the order ticket can place two orders: the only dedup check uses a key the server makes up per request, and the frontend sends none. | A duplicate live order. Severity raised from High: the document's own rule makes a double order Critical, and the code now confirms the gap. | Code-verified (`orders_place.py:1507-1527`; `audit.py:234-240`) | Read those lines: the key is a per-request UUID, so two clicks are two ids | Send a client-generated idempotency key from the ticket and dedupe on it server-side (also GAP-75). | E.2.3 |
| GAP-10 | High | Closing price | `prev_close` is frozen at the first insert (the upsert never overwrites it), so a stale broker `close_price` or a NULL first write stays wrong for that row. | Closed-hours Day P&L wrong for that row; the later `close_settled` rewrite cannot correct it. Severity lowered from Critical: the first insert normally happens at 15:31 or later, after the broker `close_price` has rolled, so exposure needs a today-dated first write before about 09:00 (admin route, cold-cache startup). | Code-verified (`daily_snapshot.py:290`) | A.4 #3 (SQL for prev_close ~ ltp rows) | Add a COALESCE against EXCLUDED for a NULL first write; alert on many rows with prev_close ~ ltp and repair by SQL from the prior batch `ltp`. | C.3 (CF2, CF3, scenario 4), E.1 |
| GAP-11 | High | Restart | The NON-MCX once-per-day sentinel is satisfied by any holdings row in the 08:00-to-08:00 window, including a mid-session write, so after a restart the 15:45 probe EOD is skipped. | The 15:45 probe EOD is deduped away; lifecycle writes remain, so the loss is partial (magnitude unknown). | Code-verified, conditional (`session_cycle.py:870-873,881-882`) | Read `session_cycle.py:868-882`; grep API logs for `SKIPPED` (A.4 #2) | Require the same close-boundary test as the MCX condition when seeding the NON-MCX sentinel. | D.3 (sentinel asymmetry), E.2 |
| GAP-12 | High | Snapshots | A startup snapshot after a restart between MCX close and 08:00 re-fetches the live book and, unless both sentinels are set, rewrites an already-final EOD row dated the old session. | An already-final EOD side can be rewritten. The earlier claim of a D+1-dated row written at 08:00-09:00 is withdrawn: from 08:00 to MCX close the startup snapshot is skipped because `nse_open` is true (the schedule calendar opens at 08:00). | Code-verified (`session_cycle.py:904-931`, overwrite at `:922`; `exchange_clock.py:638-650`) | Read `session_cycle.py:904-931` | Skip the startup snapshot when a settled row already exists for the session date. | C.3, E.1 |
| GAP-13 | High | Snapshots | The strategy snapshot fires from memory-only state on every restart after 15:45, including weekends, and rewrites the row from live marks (0.0 if live LTP is cold). | `strategy_snapshots.unrealised_pnl` replaced by later, weekend or cold values; a day is never written if the server is down 15:45-midnight. Source rated it medium; High here because it persists a wrong P&L figure (bounded to the strategy table). | Code-verified (`post_market.py:1008-1014,1040-1048`) | Dev: restart at 23:00 on a Saturday and compare `strategy_snapshots.unrealised_pnl` | Keep a DB marker, gate on trading day, and never replace a good value with a cold fallback. | D.3, E.1, F.5 |
| GAP-14 | High | Calendar | The schedule calendar never learns holidays from the YAML calendar, so on a weekday NSE holiday with no operator date row the 08:00 prev-close job, the 15:31 unsubscribe and the 15:45 snapshot still run. | A holiday-dated `daily_book` batch with a newer `captured_at` can be written; `_nav_target_is_trading_day` returns True. | Code-verified (`exchange_clock.py:638-663`; `nav_phases.py:678-690`) | A.4 #12; dev: add a holiday only to `market_holidays` and check `is_exchange_open("NSE")` at 10:00 | Have the 05:30 refresh also write holiday rows into `exchange_schedule`, or make the schedule calendar read `market_holidays`. | B.2, B.8 |
| GAP-15 | High | Orders | A held close order is released with no market-hours gate, so an overdue hold is placed hours late after a restart, or left OPEN with no broker order if the exchange is closed. | The real residual is a close order resumed at the next open, hours late. A stuck-OPEN sweep exists and re-verifies the position before re-chasing (`order_tasks.py:428-470`). | Code-verified, mostly settled (`order_release.py:650-730`; `order_hold.py:72-77`) | Read `order_release.py:650-730` | Refuse release, or re-validate price and position, when the exchange is closed or the hold is overdue. | D.3, E.2.3 |
| GAP-16 | High | Restart | A deploy can restart the API or conn-service in market hours, and a conn restart deletes `kite_tokens.json`, forcing a fresh Kite login. | Triggers the restart-dependent gaps (lost NAV or close summary, forced re-login). | Code-verified (`webhook/deploy.sh:374`) | Grep `webhook/deploy.sh` for a market-hours check (none) | Add a market-hours deferral to `webhook/deploy.sh`. | D.1, F.1 |
| GAP-17 | High | Calendar | CDS lifecycle copies the equity hours (close 15:30, unsubscribe 15:31, snapshot 15:45) although currency trades to 17:00. | CDS mid-session prices stored as EOD; `close_settled` wrong for currency. High only if CDS or BCD positions are actually held, otherwise Medium. | Code-verified (`market_lifecycle.py:613-626`; `exchange_clock.py:641`; `backend/config/backend_config.yaml:133-141`) | Read those lines; check whether currency positions are held | Give CDS/BCD their own gate: close 17:00, snapshot 17:15. | B.1 (CDS and BCD by path), C.1 |
| GAP-18 | High | Closing price | No exchange-published close, BHAV or DSP is ever fetched; the stored `ltp` (the next day's prev_close) is the broker `last_price` at close plus 15 minutes, and that +15 publish assumption is unverified. | Prev_close may differ from the official close or settlement price. | Exchange-rule assumption (and Code-verified for what the code uses: `market_lifecycle.py:50-57`) | Compare stored `ltp` with an exchange BHAV or DSP file for one day | Add an NSE BHAV and MCX settlement file fetch and reconcile with `daily_book.ltp`; make `settled_offset_min` per exchange. | C.1, F.3 |
| GAP-19 | High | Alerts-notifications | In winter the close-summary window is about one minute wide (23:59-00:00) with no catch-up, and a send that fails after sending retries and double-sends. | A missed summary for the day or a double send. | Code-verified (`api/helpers/post_market_markers.py:53-62`; `post_market.py:589-591,673-689`) | A.4 #7 | Widen the winter window and make the marker write idempotent around the send. | D.3, F.1, F.2 |
| GAP-20 | High | Housekeeping | Nothing detects a missing close snapshot or many rows with prev_close ~ ltp; `check_stale_snapshots.py` tolerates 4 days and no scheduler was found. | Every snapshot gap above goes unnoticed. | Code-verified (`/Users/ramanambore/projects/ramboq/scripts/check_stale_snapshots.py:52`) | A.4 #10 (is it scheduled anywhere?) | Add a scheduled per-session batch-existence check and a prev_close ~ ltp ratio check after each close. | C.3.5, F.4 |
| GAP-21 | High | Snapshots | Several tables use the calendar date while `daily_book` uses the 08:00 session date, so in winter the MCX `close_settled` sparkline row at 00:10 lands on D+1. | Rows attributed to the wrong day. | Code-verified (`daily_snapshot.py:1379-1380`) | Read `daily_snapshot.py:1379-1380` | Use one session-date helper for sparkline, NAV default, movers, order-book, strategy and broker-issue snapshots. | D.3, E.1, C.4 |
| GAP-22 | High | Manual action | The operator CLI P&L syncs have no session-roll gate, so a manual run before the 08:00 prev-close marker counts realised profit twice. | Double-counted realised profit in NAV. The background gate waits on the pcf marker, which is written unconditionally, so in practice it is a plain 08:00 time gate. | Code-verified (`pnl_sync_guard.py:12-18`; no reference in `/Users/ramanambore/projects/ramboq/scripts/`) | Grep `scripts/` for `wait_for_session_roll` (none) | Wire the session-roll gate into the CLI scripts. | E.2.3, F.6 |
| GAP-25 | High | Manual action | Editing today's `close_time` or `snapshot_time` fires or misses once-per-day jobs: an earlier `close_time` makes the ticker unsubscribe, MCX stop and NAV fire at once and latch. | Mid-session unsubscribe and a mid-session NAV latched as the day's NAV. Reachable only by POSTing a date row or by SQL, because PUT is broken (GAP-43). | Code-verified (`session_cycle.py:985-997,1050-1064`; `post_market.py:819-821`) | Dev: edit today's `close_time` to 5 minutes ago and watch the 30 s loop | Validate `close_time` edits against the clock and re-arm sentinels; or block edits to today's row after open. | E.2.2 |
| GAP-26 | High | Calendar | A special session added after the first daily resolve is invisible all day, so the order gate returns 409 until a restart. | Orders refused on a special session (Muhurat). | Code-verified (`broker_apis.py:2564-2565`; `market_status.py:243`) | Dev: add a special session at 10:00 and place an order | Add a cache-invalidate path or a CRUD route for `market_special_sessions` that clears the cache. | B.8, E.2.1, F.6 |
| GAP-27 | High | Calendar | Manual `market_holidays` rows are dropped from the in-memory set after each 05:30 refresh, and `/health/invalidate` does not clear Tier 2; a restart restores them. | The same holiday is honoured or ignored depending on uptime; conn_service disagrees with the API. | Code-verified (`data_refresh.py:385`; `backend/brokers/broker_calendar.py:306-318`; `backend/brokers/broker_apis.py:2898-2942`) | Dev: insert a manual holiday, wait for 05:30, call `fetch_holidays` | Merge the DB rows with the feed set instead of overwriting Tier 1. | E.2.1, F.6 |
| GAP-43 | High | Manual action | `PUT` and `DELETE /api/admin/exchange-schedule/{id}` return 500, so the operator cannot edit or delete any schedule row through the API (POST works). | The operator cannot fix the schedule via the API. Secondary: PUT defaults `source='operator'`, which excludes the row from the MCX DST sync. Severity raised from Medium. | Code-verified, reproduced for the same pattern on SQLAlchemy 2.0.48 (`InvalidRequestError`) (`exchange_schedule.py:187-212,224-245`; `database.py:54`) | Dev: PUT a date row and check for a 500 | Drop the `session.begin()` after the autobegin in PUT and DELETE; add a test that calls the handlers. | F.6 |
| GAP-61 | High | NAV | A clean admin `/nav/compute`, or a re-fired `nse:close` after a restart, overwrites the day's final `nav_daily` row, even mid-session. | A good EOD NAV replaced by an interim or wrong-dated one; only an understated forced write is protected (`nav.py:1431-1448,1459-1474`). Split from GAP-07. Severity High: needs an operator action or a restart. | Code-verified (`api/routes/nav.py:645,673`; `nav.py:1332`) | Dev: call `/nav/compute` mid-session and compare `nav_daily` | Give admin compute and the `nse:close` handler the scheduled run's never-regress rule and `NAV_KEY` marker. | E.1, E.2.3 |
| GAP-62 | High | NAV | If a leg is understated all evening, every NAV retry including the forced one is skipped because the 15:31 interim row exists, so the interim figure stays as the day's NAV. | `nav_daily` holds a figure that excludes the MCX session. Split from GAP-07. | Code-verified (`nav.py:1431-1448`) | Read `nav.py:1431-1448` | Let the forced write replace an interim row, or mark interim rows so they never count as final. | E.1, F.5 |
| GAP-63 | High | Snapshots | A later write that skips some rows advances `captured_at` only for the rows it wrote, so the skipped rows drop out of the latest batch and out of the next day's baseline. | Rows missing from the next day's baseline. Split from GAP-09; severity High because it is bounded to skipped rows. | Code-verified (`daily_snapshot.py:300-320`; `snapshot_sql.py`) | Read `daily_snapshot.py:300-320` | Stamp every row of a batch with the same `captured_at`, or choose the latest batch per row. | E.1, F.5 |
| GAP-64 | High | Snapshots | A 15:30 `nse:close` write puts a 15:30 `total_pnl` on MCX rows while `ltp` keeps the older value, and that mixed row becomes tomorrow's baseline if the 23:45 MCX write never runs. | Wrong `total_pnl` baseline. Split from GAP-09; severity High because it needs the later MCX write to fail. | Code-verified (`daily_snapshot.py:288`; `daily_snapshot_rows.py:315-329,387`) | Dev: stop the API 15:30-23:45, restart after midnight and compare `total_pnl` with the broker | Do not write `total_pnl` for an exchange that is still open. | E.1, F.5 |
| GAP-72 | High | Snapshots | A late lifecycle `close` replay runs the orphan prune hours after close, when the broker's day bucket may have dropped closed positions, although the prune's own docstring says late catch-ups must pass `market_open=False`. | Real position rows may be deleted by a replay. New gap N1. Severity High: it is the GAP-04 deletion reached through the GAP-01 replay. | Code-verified (`market_lifecycle_handlers.py:71`; `daily_snapshot.py:753-766`); whether the broker bucket really drops the rows is not checked | Read `daily_snapshot.py:753-766` | Pass `market_open=False` on replay (same fix as GAP-01). | D.3, F.5 (P2) |
| GAP-02 | Medium | Closing price | The 08:00 prev-close fix does nothing: it updates only today-dated rows, which never exist before 08:00 because earlier writes are dated the previous session. | Live readers use `daily_book.ltp` (matches CLAUDE.md), so the effect is dead code plus a misleading marker, not a wrong figure. Yesterday's close is whatever the broker's last price was at close plus 15; the money part is GAP-05 and GAP-18. Severity lowered from Critical. | Code-verified: proven inert (`daily_snapshot.py:857,639,692,724-726`; `session_cycle.py:468-473`, marker `:956-973`) | Read `session_cycle.py:468-473` (the guard tests the same row set the UPDATE targets); optional A.4 #1 | Remove or repurpose the job, or fix its date logic; until then do not rely on it. | C.3 (CF5, scenarios 2a-2f), C.1, D.3 |
| GAP-29 | Medium | Calendar | BCD and NCO are in no `exchange_schedule` gate (NCO is also missing from the MCX gate), so the schedule calendar treats them as always open. | Wrong open or closed answer for those exchanges. Consequence is larger than stated: see GAP-74 (no EOD `ltp`). | Code-verified (`exchange_clock.py:641,653,297-299`); live DB unknown | A.4 #5 | Assert that every registry exchange resolves to a gate and add BCD and NCO rows. | B.2, F.1, F.3 |
| GAP-30 | Medium | Closing price | Expiry final settlement price (NSE underlying close, MCX expiry-day DSP) is not fetched; `expiry_freeze` only preserves the last snapshot. | Devolved or expired contracts stay at last LTP. | Exchange-rule assumption | Compare an expiry-day row with the exchange settlement file | Reconcile expiry-day rows against the exchange settlement file. | C.1, F.3 |
| GAP-31 | Medium | Closing price | NSE pre-open (09:00-09:15) is not modelled: rows are pinned to prev_close and show zero move until 09:15 even if the real open gaps. | Zero Day P&L move shown at the open. | Exchange-rule assumption | Look at positions at 09:10 on a gap day | Expose an indicative price when available, tagged apart from `pending_open`. | C.1, F.3 |
| GAP-32 | Medium | Calendar | NAV and strategy snapshots have no trading-day gate, so they can write rows on weekends and holidays. | A clean NAV compute is written on any day; carry-forward applies only when understated (`nav.py` `write_nav_snapshot`; `nav_phases.py:760-763`). | Code-verified (`post_market.py:711-743,993-1078`) | Read `nav_phases.py:760-763` | Add a trading-day gate to both jobs. | B.8, F.1 |
| GAP-33 | Medium | Alerts-notifications | The 05:35 report marker is written before the send, so any failure, pause or restart mid-send loses the report. | Lost report (no money figures). | Code-verified (`session_cycle.py:1881-1890`) | Read `session_cycle.py:1881-1890` | Write the marker after a successful send. | D.3, F.2 |
| GAP-34 | Medium | Alerts-notifications | `market-open-nse` can miss its day (360 s window, first post-restart cycle delayed a full interval) and always fires at 09:15 even when a special session opens later. | Missed or mistimed open alert. Whether it fires on an NSE holiday when MCX is open is unclear. | Code-verified (`agent_engine_windows.py:94`; `perf_refresh.py:1634`) | Dev: restart at 09:14:30 | Tie the alert to the open transition instead of a fixed time. | D.3, F.1, F.2 |
| GAP-35 | Medium | Alerts-notifications | The daily-content give-up and digest are lost if the process restarts after 08:00. | Stale Market page, no give-up alert. | Code-verified | Dev: stop the API 07:50-08:10 on a day Gemini failed | Allow a catch-up after 08:00. | D.2, F.2 |
| GAP-36 | Medium | Calendar | The holiday refresh gives up after 08:00 yet still marks done, so there is no retry that day. | Missing or stale holiday set for the day. | Code-verified (`data_refresh.py:411-417,503`) | Read `data_refresh.py:411-417,503` | Do not mark done on give-up. | F.2 |
| GAP-37 | Medium | Restart | A conn restart on deploy deletes `kite_tokens.json` and forces a re-login; the cool-off streak is in memory and the file write is a non-atomic read-modify-write in `/tmp`. | Re-login and possible stale feed. | Code-verified | Push a prod change under `backend/shared/` during market hours on dev | Persist the streak and write the file atomically. | D.2, F.2 |
| GAP-38 | Medium | Alerts-notifications | Latch hydration runs once per process, so a DB hiccup starts cold and can re-alert standing breaches after the cooldown. | Repeat alerts. | Code-verified | Read `agent_engine.py:288-355` | Retry hydration or re-hydrate on the next cycle. | D.3, F.2 |
| GAP-39 | Medium | Housekeeping | `visitor_log` adds to `request_count` on every restart and nightly run because each parses the whole day's log. | Inflated visitor counts. | Code-verified (`backend/scripts/visitor_report.py:357,368`; `ops_tasks.py:219,259`) | Restart the API twice and compare `request_count` for one IP | Make the write a set of the day's total instead of an add. | E.1, F.5 |
| GAP-40 | Medium | Orders | `trade_fills` may duplicate or drop fills: live and Console `trade_id` parity and MCX quantity units are unproven, and fills during an outage come back only via Console (T+1). | Duplicate or missing fills. | Needs runtime check | A.4 #9 | Prove `trade_id` parity or normalise keys. | E.1, F.5 |
| GAP-41 | Medium | Housekeeping | `intraday_bars` persists today's forming bar with DO NOTHING and counts a non-empty hit as complete. | Past-session reads can use a bar frozen mid-formation. | Code-verified | Read `intraday_store.py:126-197` | Skip persisting the forming bar. | E.1, F.5 |
| GAP-42 | Medium | Snapshots | `daily_book` `trades` rows collapse to one row per symbol per day because the key has no trade id. | Lost fill detail; `_exchange_order_map` reads these rows. | Code-verified | Read `daily_snapshot_rows.py:392-416` | Add the trade id to the key. | E.1, F.5 |
| GAP-44 | Medium | Snapshots | `write_dhan_derived_pnl_rows` deletes all derived rows for an account and inserts new ones, so an empty `own_groups` (partial tradebook fetch) wipes the account's derived rows. | Lost Dhan derived P&L rows. | Code-verified | Read the writer in E.1 matrix | Refuse to delete when `own_groups` is empty. | E.1 |
| GAP-45 | Medium | Alerts-notifications | Whether event-agent evaluation dedups alert sends after a restart was not read, and `app_messages`/`log_events` are plain INSERTs, so a replay duplicates. | Possible duplicate alerts. | Needs runtime check | Read the event-agent dispatch path | Read the dispatch path, then add a dedup key if absent. | E.1 |
| GAP-66 | Medium | Closing price | The equity-segment pre-open pin also covers CDS and BCD from 09:00 to 09:15 although currency trades from 09:00. | Pin shows zero move 09:00-09:15 for currency. Split from GAP-17; Medium and only if currency positions are held. | Code-verified (G6; `snapshot_gate.py:249-327`) | Look at a CDS position at 09:05 | Derive the pin for CDS/BCD from `currency_hours`. | C.1, F.3 |
| GAP-67 | Medium | Calendar | The closed-hours skip loops resolve the segment with the gate name `NON-MCX` instead of NSE, so the NSE feed is called and cached under the wrong key and special-session lookup is always empty. | An NSE Muhurat entered under `NSE` is invisible to the order-poll and trailing-stop loops; polling may stop at a stale close (runtime unconfirmed). Only `NON-MCX` is wrong; `MCX` is a valid key. | Code-verified, partly (`market_status.py:38`, cold-cache fallback `:47`) | Read `market_status.py:16-61` | Pass `NSE` as the holiday exchange for the `NON-MCX` gate. | B.8, E.2.1, F.6 |
| GAP-73 | Medium | Snapshots | If the schedule cache is empty at boot, `is_trading_day_today` fails open and `is_exchange_open` fails closed, so the startup snapshot runs with `market_open=False` mid-session and stores mid-session prices as EOD. | A mid-session "EOD" row. New gap N2. Needs `seed_and_warm` to fail at boot. | Code-verified (`exchange_clock.py:428-429`; `session_cycle.py:904-931`) | Read the two lines in `exchange_clock.py:428-429` | Make the startup snapshot refuse to run while the schedule cache is cold. | C.3, D.1 |
| GAP-74 | Medium | Closing price | BCD and NCO rows never get an EOD `ltp`: their rows are built with `mid_session = is_exchange_open(exchange)`, which is always true for an exchange in no gate, so probe and lifecycle writes store NULL `ltp`. | No next-day baseline for those exchanges; matters only if such positions are held. New gap N3. | Code-verified for the gate (`daily_snapshot.py:147,228`); depends on the NULL-`ltp` row builder (`daily_snapshot_rows.py:174`), which the review did not read | A.4 #5; read `daily_snapshot_rows.py:174` | Add BCD and NCO to a gate (GAP-29). | B.2, E.1 |
| GAP-75 | Medium | Orders | The ticket cannot dedupe a double click without a client-generated key (root cause of GAP-23). | See GAP-23. New gap N4; counted separately because the fix is in the frontend. | Code-verified (`orders_place.py:1507-1527`) | As GAP-23 | Generate a key in the frontend and send it with the order. | E.2.3 |
| GAP-76 | Medium | Restart | If there are no MCX positions on a day, the MCX sentinel never seeds, so every restart between MCX close and 08:00 runs a full live startup snapshot over the final NSE rows and resets the settled flag and `captured_at`. | Same class as the 2026-11-05 incident. New gap N5. | Code-verified (`session_cycle.py:855-857,922-931`) | Dev: restart at 00:30 on a day with no MCX positions | Seed the MCX sentinel from the schedule, not from MCX position rows. | D.3, E.1 |
| GAP-24 | Low | Housekeeping | Unique constraints exist only in model metadata (`create_all`); if a prod table pre-dates its constraint, every `ON CONFLICT` write would raise. | Snapshot and NAV writes would fail outright, which would already be visible daily. Severity lowered from High. | Needs runtime check; code (`models_ops.py:375`, no DDL in `database_migrations.py`) | A.4 #4 (`\d daily_book`) | Run `\d` on prod and add explicit unique-index migrations. | E.1 |
| GAP-28 | Low | Calendar | The seeded MCX `exchange_schedule` row closes 23:30; if it is not shifted to the winter 23:55 close, the 23:45 snapshot fires before the real close. | Mid-session MCX prices stored as EOD. Largely settled: the row is synced daily when `source='system'` (`broker_calendar.py:174-250`, called from `data_refresh.py` ~378 and the restart catch-up `:516-523`). Residual: an operator-edited row or a failed sync. Severity lowered from Medium. | Needs runtime check (residual only) | A.4 #5 | Daily assert: MCX `snapshot_time` >= actual close + offset. | C.1, F.3 |
| GAP-47 | Low | Closing price | The 15:40-16:00 NSE post-close session is unmodelled and the 15:45 snapshot lands inside it; likely benign if trades occur at the close price. | Probably none. | Exchange-rule assumption | Compare a 15:45 `ltp` with the close | None unless a difference is seen. | C.1, F.3 |
| GAP-48 | Low | Housekeeping | Stale comments and docs mention '16:15 / 00:15 / 45-min' (`kite_ticker.py:745-748`, `session_cycle.py:169`, `lifecycle.py:67`). | Misleads reviewers. | Code-verified | Grep the files named | Refresh the comments. | B.2.3, F.1, F.3 |
| GAP-49 | Low | Closing price | MCX holiday evening: `close_settled` is skipped if the exchange reopened inside the window, and the evening session's own close must still settle. | Possible missed settle on a holiday evening. | Code-verified | Read `market_lifecycle.py:280-310` | Test an MCX holiday evening. | C.1, F.3 |
| GAP-50 | Low | Housekeeping | Events after 23:45 are never aggregated into `broker_issue_daily` unless a restart follows, and the `event_ts::date` day basis (UTC or IST) is unknown. | Wrong daily broker-issue counts. | Needs runtime check (`ops_tasks.py:275`) | A.4 #6 (DB timezone) | Use an explicit IST date in the query. | E.1, F.2 |
| GAP-51 | Low | Alerts-notifications | The weekly visitor Telegram is lost on a restart around 23:35 on Sunday. | Lost message. | Code-verified | Read `ops_tasks.py:210,257` | Add a marker with catch-up. | F.2 |
| GAP-52 | Low | Restart | The post-midnight MCX stop uses calendar-today gate rows and is skipped on Sat/Sun 00:xx (harmless in conn mode; unclear in direct mode). | Possibly ticker left running. | Needs runtime check | Read `session_cycle.py:1050-1053` | Use the prior session's gate row after midnight. | F.2 |
| GAP-53 | Low | Restart | Every API restart re-downloads instruments at +120 s (dev and prod), and intraday equity points are lost on restart. | Extra load; chart gaps. | Code-verified | Read `data_refresh.py:52`, `perf_refresh.py:47` | Persist intraday points or skip the warm when the cache is fresh. | D.2, F.2 |
| GAP-54 | Low | Calendar | A same-day `market_segments` YAML edit needs a restart of both API and conn_service, contrary to a docstring. | The edit has no effect until restart. | Code-verified (`date_time_utils.py:548-553`) | Read the docstring and `utils.py:46-54` | Fix the docstring. | E.2.1, F.6 |
| GAP-55 | Low | Manual action | The MCX DST sync only updates `source='system'` rows, so the first operator PUT silently disables it for that row. | The DST close time is no longer synced for an edited row. | Code-verified (`broker_calendar.py:232`) | Read `broker_calendar.py:232` | Keep `source='system'` on edits that do not change the close time. | E.2.3, F.6 |
| GAP-56 | Low | Housekeeping | The `claude-market` plist runs at 05:45 local time and the Mac may observe US DST. | May fire at the wrong IST hour. | Needs runtime check | Check the Mac time zone | Use an explicit UTC-based schedule. | F.1 |
| GAP-57 | Low | Housekeeping | The hygiene wall cap is 6 h in `run.sh:6` and 9 h in `hygiene.yaml:5`. | Config drift. | Code-verified | Read both files | Pick one value. | F.1 |
| GAP-58 | Low | Housekeeping | The TLM cron has two conflicting documented schedules. | Operator confusion. | Code-verified | Read `TLM_GUIDE.md:175-209` | Keep one schedule. | F.1 |
| GAP-59 | Low | Closing price | The 08:00 fix sets its once-per-day marker even after an empty settlement map, an exception, a cold cache or an EOD-guard skip, with no retry. | No money effect today because the fix is inert (GAP-02); it would matter if the job were repurposed. Split from GAP-02. | Code-verified (`session_cycle.py:956-973`; `daily_snapshot.py:724-726`) | A.4 #1, #2 | Write the marker only on success if the job is kept. | C.3 (scenarios 2b-2d), D.1 |
| GAP-60 | Low | Housekeeping | The 08:00 fix's comment says fail-open when the cache is empty, but `_is_market_day_today()` is fail-closed. | Misleading comment; a cold cache returns 0 and the marker is still written. Split from GAP-02. | Code-verified (`daily_snapshot.py:592` vs `exchange_clock.py:450-451`) | Read both lines | Fix the comment. | C.3 (scenario 2f) |
| GAP-65 | Low | Restart | In winter the 00:10 MCX probe stamps the calendar date D+1, so the 08:00 prev-close tick sees its sentinel and skips the transition. | Deterministic every winter night when the process is not restarted between 00:10 and 08:00; the only effect is a daily false WARNING, because the fix is inert. Split from GAP-11. | Code-verified (`session_cycle.py:85,101,460-463,956-967`) | A.4 #2 (grep `transition SKIPPED`) | Stamp the session date, not the calendar date. | D.3 (sentinel asymmetry) |
| GAP-68 | Low | Manual action | Draft create has no dedup and no market gate, so two clicks make two draft rows. | Operator surprise. Split from GAP-55. | Code-verified (`orders.py:2091`) | Read `orders.py:2091` | Dedupe drafts per ticket. | E.2.3, F.6 |
| GAP-69 | Low | Manual action | `fresh=1` pre-open leaves a documented residual gap where a live call can pair reset balances with frozen positions. | Operator surprise. Split from GAP-55. | Code-verified (documented) | Read `fresh_live_call_allowed` (`snapshot_gate.py:623`) | None until the design changes. | E.2.3, F.6 |
| GAP-70 | Low | Manual action | Malformed `extra_trading_days` entries are silently skipped with a log and PATCH does not validate. | A typo drops a trading day without warning. Split from GAP-55. | Code-verified (`date_time_utils.py:89`) | Read `date_time_utils.py:89` | Validate in PATCH. | E.2.1, F.6 |
| GAP-71 | Low | Manual action | An agent saved with a past `fire_at_time` silently never fires that day. | Operator surprise. Split from GAP-55. | Code-verified (`agents.py:390,534`; `agent_engine_windows.py:95`) | Read those lines | Warn on save when the time has passed. | E.2.3, F.6 |
| GAP-77 | Low | Calendar | The weekend 08:00 tick fires on Sat/Sun and builds the settlement map from the broker before the fix returns 0; whether that fetch is gated was not checked. | A needless broker call on weekends. New gap N6. | Code-verified for the tick (`exchange_clock.py:207-208`; `session_cycle.py:970`; `broker_fetch.py:385-395`) | Read `broker_fetch.py:385-395` | Gate the settlement-map fetch on a trading day. | B.8 |
| GAP-78 | Low | Calendar | Two minor items: `_WIDEST_MARKET_WINDOW` ends at a static 23:30, so the holiday probe is suppressed 23:30-23:55 in winter; and a cold resolve under the key `NON-MCX` may write `market_holidays` rows under that name (inferred, not traced). | Minor probe and data-hygiene effects. New (review minors). | Code-verified for the window (`date_time_utils.py:129`); the second item is inferred from `broker_apis.py:2936-2942` | Read `date_time_utils.py:129` | Derive the window end from the MCX close. | B.1 |
| GAP-79 | Medium | Frontend | `frontend/src/lib/marketHours.js` carries its own NSE open/close (`NSE_OPEN_MIN` 09:15, `NSE_CLOSE_MIN` 15:30, `MCX_OPEN_MIN` 09:00, the 17:00 evening start, the 08:00 book grace start, lines 37-39, 106, 261, 334). Only the MCX close is resolved per date. | A special session (Muhurat, early close) or an edited `exchange_schedule` row is invisible to the UI gates, which then disagree with the backend. | Code-verified (`marketHours.js:37-39,106,261,334`) | Read those lines; set a special session and compare `isNseOpen()` with `/api/market/status` | Read open/close per segment from the market-status payload (already fetched by `fetchMarketStatus`), keep the literals only as the cold-start fallback in one place. Not changed: frontend gate needed. | A.3, C.4 |
| GAP-80 | Medium | Config | `backend_config.yaml` `market_segments` (lines 118-131), `currency_hours` (143-146) and `holiday_refresh_time` (150) are a second schedule beside `exchange_schedule`. The commodity 23:30 is the US-daylight-saving value only. | An edit in one place does not move the other; readers that skip `resolve_dst_aware_sessions()` get the wrong MCX close for half the year. | Code-verified (YAML lines above; comment added 2026-12-24) | `grep -rn hours_end backend/` and check each reader resolves | Derive the YAML windows from the schedule rows at load, or delete the YAML values once every reader uses `exchange_clock`. | B.1 |
| GAP-81 | Medium | Calendar | The equity defaults `"09:15"` / `"15:30"` are repeated as `.get(...)` fallbacks in `calendar_gate.py:461-470`, `market_lifecycle.py:591-599`, `action_send_market_status.py:61-62`, `agent_engine_windows.py:272-274`. | Fallback only, but five copies drift. The ones in `date_time_utils.py`, `expiry.py`, `session_cycle.py` and `market_status.py` now read `market_times.py`. | Code-verified | `grep -rn '"09:15"' backend/` | Point the remaining copies at `market_times.NSE_OPEN_STR` / `NSE_CLOSE_STR`. | B.1 |
| GAP-82 | Low | Positions | Read-path literals: `positions_model_pnl.py:445,574` (08:00 session start), `positions.py:2219` (prior-day 15:30 baseline), `snapshot_gate.py:201-209` (17:00 and 15:30). | Same value as the schedule today; wrong if a row is edited or a special session shortens the day. | Code-verified | Read the lines | Resolve through `exchange_clock` and `market_times`. Not changed here: these files belong to the #25 steps 1-2 read-path work. | C.2 |
| GAP-83 | Low | Background | The strategy snapshot waited for a fixed 15:45 (`post_market.py:1012`). | Wrong on a shortened session. Resolved 2026-12-24: now `market_times.nse_snapshot_time()` (schedule row snapshot time, else close + 15). | Code-verified; resolved | Read `post_market.py` | None, keep the test. | B.4 |
| GAP-84 | Low | Background | The market-status report started at a fixed 05:35 (`session_cycle.py:1866`) and its seeded agent spec carries `fire_at_time` 05:35 and 09:15 (`agent_engine_specs.py:1438,1289`). | The code now derives 05:35 from `holiday_refresh_time` + 5 min (resolved); the seed literals remain and do not follow a changed refresh time or open. | Code-verified | Read the lines | Seed the spec times from the same helpers, or drop `fire_at_time` for event-driven specs. | B.6 |
| GAP-85 | Low | Background | Fixed post-midnight guards: `dtime(2, 0)` in `session_cycle.py:547,603,1056,1160`, `post_market.py:1093`, and the 02:30-04:00 hedge window (`post_market.py:1157`). | Correct while the winter settlement stays at 00:10; they silently assume a close + 15 min below 02:00. | Code-verified | Read the lines | Name them in `market_times.py` with the assumption, or derive from the snapshot offset. | D.1 |
| GAP-86 | Low | Calendar | `database.py:773-782` seeds the 2026 Diwali Muhurat special sessions with fixed times. | A dated seed, correct for 2026 only; no row exists for later years. | Code-verified | Read the seed | Add a yearly operator reminder or a refresh from the exchange circular. | B.8 |
| GAP-87 | Low | Settings | Three copies of a time default: `algo.expiry_check_time` "09:20" (`settings.py:576`, `post_market.py:108`), `holiday_refresh_time` "05:30" (`data_refresh.py:232,511`, `metric_is_past_holiday_refresh.py:16`), `market.claude_wait_until_ist` "06:45" (`claude_market_seeds.py:13`, `claude_market.py:34`). | A change in one copy leaves the others on the old default. | Code-verified | Read the lines | One accessor per setting. | B.1 |
| GAP-88 | Low | Background | `pnl_sync_guard.py:25-27` fixes the Console sync windows (22:00, 08:00, 12:00). | Business windows, not exchange hours; the 08:00 now reads `market_times.SESSION_RESET`. | Code-verified | Read the lines | None unless the sync moves. | B.7 |
| GAP-89 | Low | Calendar | The visitor report fired at a fixed 23:35 and the broker-issue aggregation at 23:45, both before the winter close. | Resolved 2026-12-24: both follow `mcx_close_time()` (close + 5 and close + 15 min). | Code-verified; resolved | Read `ops_tasks.py` | The scheduling arithmetic has no direct test yet. | B.5 |
| GAP-90 | Medium | Process | Before 2026-12-24 nothing stopped a new market-hour literal. `test_market_hour_literals.py` now fails on any new `time(H, M)` or "HH:MM" in backend code outside `market_times.py` and `exchange_clock.py`; the allow-list (`market_hour_literals_allowlist.json`) holds the residual count and may only shrink. | Residual: 69 literals in 19 files (backend only). The frontend and `scripts/` are not covered. | Code-verified | Run the test | Shrink the allow-list as GAP-79 to GAP-87 close; add a frontend counter. | A.3 |

**Crosswalk: old ID to GAP id** (sorted by old ID; Part F keeps the old lists verbatim). Where a bundled old entry was split, every resulting GAP id is listed.

| Old ID | GAP id |
|---|---|
| D1 | GAP-07, GAP-19 |
| D2 | GAP-33 |
| D3 | GAP-34 |
| D4 | GAP-35 |
| D5 | GAP-13 |
| D6 | GAP-59 |
| D7 | GAP-59 |
| D8 | GAP-01 |
| D9 | GAP-51 |
| D10 | GAP-09 |
| D11 | GAP-50 |
| D12 | GAP-37 |
| D13 | GAP-21 |
| D14 | GAP-15 |
| D15 | GAP-38 |
| D16 | GAP-52 |
| D17 | GAP-53 |
| D18 | GAP-53 |
| D19 | GAP-36 |
| D20 | not a gap (informational) |
| G1 | GAP-02 |
| G2 | GAP-59 |
| G3 | GAP-18 |
| G4 | GAP-18 |
| G5 | GAP-31 |
| G6 | GAP-66 |
| G7 | GAP-17 |
| G8 | GAP-47 |
| G9 | GAP-48 |
| G10 | GAP-59 |
| G11 | GAP-09 |
| G12 | GAP-30 |
| G13 | GAP-28 |
| G14 | GAP-29 |
| G15 | GAP-49 |
| C1 | GAP-03 |
| C2 | GAP-05 |
| C3 | GAP-06 |
| C4 | GAP-10 |
| C5 | GAP-12 |
| C6 | GAP-02 |
| C7 | GAP-08 |
| C8 | GAP-20 |
| P1 | GAP-64 |
| P2 | GAP-01, GAP-03, GAP-04, GAP-72 |
| P3 | GAP-02, GAP-10 |
| P4 | GAP-61, GAP-62 |
| P5 | GAP-09 |
| P6 | GAP-63 |
| P7 | GAP-39 |
| P8 | GAP-40 |
| P9 | GAP-41 |
| P10 | GAP-13 |
| P11 | GAP-42 |
| P12 | GAP-21 |
| M1 | GAP-08 |
| M2 | GAP-14 |
| M3 | GAP-27 |
| M4 | GAP-25, GAP-07 |
| M5 | GAP-65 |
| M6 | GAP-11 |
| M7 | GAP-67 |
| M8 | GAP-43 |
| M9 | GAP-26 |
| M10 | GAP-61 |
| M11 | GAP-15 |
| M12 | GAP-22 |
| M13 | GAP-54 |
| M14 | GAP-55, GAP-68, GAP-69, GAP-70, GAP-71 |
| s9 #1 | GAP-14 |
| s9 #2 | GAP-29 |
| s9 #3 | GAP-19 |
| s9 #4 | GAP-32 |
| s9 #5 | GAP-13 |
| s9 #6 | GAP-14 |
| s9 #7 | GAP-48 |
| s9 #8 | GAP-34 |
| s9 #9 | GAP-17, GAP-29 (BCD part) |
| s9 #10 | GAP-16 |
| s9 #11 | GAP-56 |
| s9 #12 | GAP-57 |
| s9 #13 | GAP-26 |
| s9 #14 | not a gap (GAP-46 removed after code check) |
| s9 #15 | GAP-58 |
| 14b #1 | GAP-01 |
| 14b #2 | GAP-02, GAP-59 |
| 14b #3 | GAP-07 |
| 14b #4 | GAP-15 |
| 14b #5 | GAP-11 |
| 14b #6 | GAP-13 |
| 14b #7 | GAP-19 |
| 14b #8 | GAP-09 |
| 14b #9 | GAP-21 |
| 14b #10 | GAP-33, GAP-34, GAP-35, GAP-51 |
| 14b #11 | GAP-38 |
| 14b #12 | GAP-50 |
| 14b #13 | GAP-37 |
| CF1 | GAP-05 |
| CF2 | GAP-10 |
| CF3 | GAP-10 |
| CF4 | context fact for GAP-03 (no gap of its own) |
| CF5 | GAP-02 |
| CF6 | GAP-03 |
| 14b sentinel asymmetry | GAP-11, GAP-65 |
| 2a | GAP-02 |
| 2b | GAP-59 |
| 2c | GAP-59 |
| 2d | GAP-59 |
| 2e | not a gap (harmless scenario) |
| 2f | GAP-60 |
| E1 cross-cutting fact (constraints) | GAP-24 |
| E1 matrix (Dhan derived) | GAP-44 |
| E1 matrix (event-agent dedup) | GAP-45 |
| E2.3 orders row | GAP-23, GAP-75 |
| s1 item 1 | GAP-14 |
| s1 item 2 | GAP-29 |
| s1 item 3 | GAP-48 |
| s1 item 4 | not a gap (informational) |
| s1 item 5 | not a gap (informational) |
| s15 startup-snapshot matrix row | GAP-12, GAP-76 |

Not a gap / informational (the single copy of this list):

| Old ID | Why it is not a gap |
|---|---|
| D20 | Informational: areas not reviewed in detail (`ticker_watchdog`, `warm_tasks`, `order_poll`, `trade_fill_poll`, `entry_baseline_reconcile`, `dhan_pnl_sync`); listed in F.7, not a confirmed gap. |
| s1 item 4 | Informational: MCX agri has no distinct handling (one commodity window); no defect claimed. |
| s1 item 5 | Informational: no ARQ cron; the post-market 'cron' is an asyncio loop; no defect claimed. |
| s9 #14 (was GAP-46) | Removed after the code check: `ticker_watchdog` returns only if the cutover flips off at runtime, and the restarted task then enters the direct-mode `while True`; one restart, no loop (`api/background_tasks/ticker_watchdog.py:367-389,426-430`). |
| CF4 | A context fact (snapshot `ltp` is broker REST `last_price`, not the ticker map), not a defect. |

Notes on splits: GAP-02 was split into GAP-02 (inert fix), GAP-59 (marker set on failure) and GAP-60 (comment contradiction); GAP-07 into GAP-07, GAP-61, GAP-62; GAP-09 into GAP-09, GAP-63, GAP-64; GAP-11 into GAP-11 and GAP-65; GAP-17 into GAP-17 and GAP-66 (its BCD-in-no-gate part is GAP-29); GAP-26 into GAP-26 and GAP-67; GAP-55 into GAP-55 and GAP-68 to GAP-71. New from the cross-check: GAP-72 (N1), GAP-73 (N2), GAP-74 (N3), GAP-75 (N4), GAP-76 (N5), GAP-77 (N6), GAP-78 (minor items). The 2026-12-24 sweep for hard-coded market-hour literals added GAP-79 to GAP-90; GAP-78's window item, GAP-83, GAP-84 (code part) and GAP-89 were resolved in the same change.

### A.4 Runtime checklist (only live logs, the DB or an ops decision can answer these)

*Each row has an exact check, the expected result, and what it decides. Rows the code now answers were deleted: whether the 08:00 fix no-ops on weekends (yes, it returns 0 on weekends and override holidays but runs on a weekday holiday with no override row, `daily_snapshot.py:593-595`, `exchange_clock.py:437-455`), whether `market_open=True` nulls `ltp` on mid-session writes (yes, per row via the schedule calendar, `daily_snapshot.py:147,228`), whether the ticket path has an idempotency key (no usable one, GAP-23), whether `release_held_order` refuses on a closed exchange (no gate, GAP-15) and whether the winter 23:55 close is in the schedule row (synced daily when `source='system'`, GAP-28). The SSH check from the review machine was blocked, so nothing below has been run.*

| # | Exact check | Expected result | If yes | If no | Gaps |
|---|---|---|---|---|---|
| 1 | grep API logs for `[PREV-CLOSE-FIX] mode=new-session` and read `updated=` | `updated=0` every day | Runtime confirms the fix is inert (GAP-02); plan to remove or repurpose it | A non-zero `updated=` means the fix does write; re-rate GAP-02 and GAP-59 upward | GAP-02, GAP-59 |
| 2 | grep API logs for `CloseReset SKIPPED` and `prev_close new-session transition SKIPPED` | The transition line appears on winter nights | Confirms GAP-65 (harmless daily WARNING) and shows how often the EOD guard skips | Never seen: restarts are rare, nothing to do | GAP-11, GAP-65 |
| 3 | `SELECT date, kind, COUNT(*), COUNT(*) FILTER (WHERE ABS(prev_close-ltp)<0.005) FROM daily_book GROUP BY 1,2` | Few or no prev_close ~ ltp rows | Many rows: GAP-10 is live; repair by SQL from the prior batch `ltp` | None: GAP-10 stays a latent risk | GAP-10 |
| 4 | `\d daily_book` and `\d` on `trade_fills`, `nav_daily`, `strategy_snapshots`, `movers_snapshots`, `order_book_snapshots` | Every unique constraint present | Present: close GAP-24 | Missing: GAP-24 becomes High, add migrations at once | GAP-24 |
| 5 | `SELECT * FROM exchange_schedule` for BCD, NCO, date overrides and the MCX default row (`source`, `close_time`) | BCD/NCO absent; MCX default row `source='system'` with close 23:55 in winter | BCD/NCO absent: GAP-29 and GAP-74 are live | MCX row operator-edited or 23:30 in winter: GAP-28 becomes High | GAP-28, GAP-29, GAP-74 |
| 6 | `SHOW timezone;` on the DB used by `broker_issue_daily` | IST or UTC | UTC: day basis differs from the IST `target_date`, GAP-50 confirmed | IST: close GAP-50 | GAP-50 |
| 7 | Dev: restart the API at 23:44:30 for 2 minutes; check `task_markers.close_summary_done_date` and `nav_daily` | Summary and NAV both missing for the day (winter) | Confirms GAP-07 and GAP-19 | Present: re-check the window logic | GAP-07, GAP-19 |
| 8 | Dev: kill the process seconds after the NSE close, restart at 07:00 next morning; compare `daily_book.captured_at` and `nav_daily` | Settled rows overwritten and a `nav_daily` row dated today | Confirms GAP-01 (and GAP-72 if rows vanish) | Replay did not fire: re-check the 26 h lookback state | GAP-01, GAP-72 |
| 9 | `task_markers.trade_fill_reconcile_last`: compare `present` and `inserted` after a reconcile run | `inserted` near 0 | High `inserted`: `trade_id` does not match, GAP-40 confirmed | Close GAP-40 | GAP-40 |
| 10 | Is `scripts/check_stale_snapshots.py` scheduled anywhere (cron, launchd, systemd)? | Not scheduled | Not scheduled: GAP-20 stands | Scheduled: lower GAP-20 | GAP-20 |
| 11 | Read the broker adapters and `remote_broker._call`: can positions come back as None or `{}` instead of an exception? | Raises on failure | Returns None/`{}`: GAP-04 is reachable, fix first | Raises: GAP-04 is latent | GAP-04 |
| 12 | Ask: does an operator runbook add holidays to both calendars? | No | No: GAP-14 is live on every weekday holiday | Yes: GAP-14 depends on discipline, still fragile | GAP-14 |

---

## Part B - The market day explained (reference)

*In plain words: how the system decides a market is open, what runs when, and how weekends/holidays/special sessions change it.*

### B.1 Config sources and defaults (old section 2)

| Item | Value | Source |
|---|---|---|
| `market_segments.equity` | exchanges NSE, BSE, NFO, BFO, CDS, BCD. Session 09:15-15:30. `holiday_exchange` NSE. `evening_open_on_holidays` false | `backend/config/backend_config.yaml:108-118` |
| `market_segments.commodity` | exchanges MCX, NCO. Session 09:00-23:30 (static). `holiday_exchange` MCX. `evening_open_on_holidays` true | `backend_config.yaml:119-126` |
| `currency_hours` | 09:00-17:00. `holiday_exchange` NSE. Weekends closed. Outside `market_segments` on purpose. Used by the order-hours gate only | `backend_config.yaml:133-141` |
| `holiday_refresh_time` | "05:30". Retries every 30 min until 08:00 on failure | `backend_config.yaml:145` |
| `deploy_branch` | main | `backend_config.yaml:59` |
| Exchange registry | 8 exchanges. NSE, BSE, NFO, BFO, CDS, BCD are segment `equity`; MCX, NCO are `commodity`. CDS and BCD carry `hours_group="currency"` | `backend/shared/exchanges.py:93-102,127-129` |
| `exchange_schedule` seed, gate `NON-MCX` | open 08:00, close 15:30, snapshot_time NULL (derived close+15 = 15:45), reset 08:00, weekdays Mon-Fri, source `system` | `exchange_clock.py:638-650` |
| `exchange_schedule` seed, gate `MCX` | open 08:00, close 23:30, snapshot NULL (derived 23:45), reset 08:00, weekdays Mon-Fri | `exchange_clock.py:651-663` |
| Derived snapshot time | `snapshot_time` if set, else `close_time + 15 min`; midnight wrap handled | `exchange_clock.py:460-530` |
| MCX DST rule | 23:30 if the US Eastern date is in DST, else 23:55 (zoneinfo) | `backend/api/algo/derivatives.py:150-178` |
| DST sync into the DB row | `_sync_mcx_dst_close_time_coro` updates the default MCX row (`source='system'`, `date IS NULL`, `session_name='regular'`) inside the 05:30 holiday refresh | `backend/brokers/broker_calendar.py:174-250` |
| "Gate" window used by background tasks | `_get_segments()` returns 08:00 to close (not 09:15). Falls back to a hardcoded copy when the schedule cache is cold or no rows (weekend/holiday-override day) | `bt/market_status.py:16-61` |
| `market_lifecycle.settled_offset_min` | 15 | `backend/api/algo/market_lifecycle.py:57,505-519` |
| `market.extra_trading_days` | CSV of dates, default empty; weekend/holiday dates forced open | `settings.py:116`, `date_time_utils.py:89-117` |
| `simulator.block_during_market_hours` | False | `settings.py:246` |
| `performance.refresh_interval` | 5 (minutes) | `settings.py:177` |
| `performance.open_summary_offset_min` / `close_summary_offset_min` | 15 / 15 | `settings.py:185,188` |
| `polling.slow_ms` | 60000 | `settings.py:161` |
| `polling.trade_fill_poll_seconds` | 20 (floor 10) | `settings.py:165` |
| `orders.open_order_watchdog_seconds` | 60 (floor 60) | `settings.py:627` |
| `orders.order_poll_seconds` | derived max(60, `performance.refresh_interval` x 60) = 300 | `backend/api/algo/order_poll.py:271-293` |
| `hold.agent_close_auto_release_poll_seconds` | 30 (floor 30) | `bt/order_tasks.py:651` |
| `algo.expiry_check_time` | "09:20" | `settings.py:575` |
| `visitors.report_time_ist` | "23:35" | `settings.py:263` |
| Retention (days) | algo_events 30, algo_order_events 90, auth_tokens 7, audit_log 365, visitor_log 90, impersonation 365, admin_email 90, perf_snapshots 365; simulator iteration 30; MCP audit 90 | `settings.py:257,292,305-346` |
| `perf_snapshot.runtime_enabled` / `runtime_timeout_s` | False / 600 | `settings.py:356,364` |
| `hedge_proxies.regression_*` | enabled True, max_age 7, window 60 | `settings.py:375-385` |
| `market.claude_primary_enabled` / `market.claude_wait_until_ist` | False / "06:45" | `backend/shared/helpers/claude_market_seeds.py:7-13`, `bt/claude_market.py:24-45` |

#### `is_market_open()` precedence (`date_time_utils.py:424-508`)
1. A special-session row for today overrides everything. Test is `start <= t < end`, half-open (`:190-198`). A zero-width row means closed all day.
2. If today is in `holiday_set`: open only if `evening_open_on_holidays` and `t >= 17:00` and `weekday < 5` and the clock is in a session window (`:498-499`). Otherwise closed.
3. If the clock is outside the windows, closed. The window test is inclusive, `w_start <= t <= w_end`, with `t` truncated to the minute (`:487`), so a segment reads open through the whole end minute (15:30:59).
4. Otherwise `is_trading_day()` decides. A weekend or a holiday-set date is closed; in that case, when `exchange=` is passed and the clock is 09:00-23:30 (`_WIDEST_MARKET_WINDOW`, `:129`), a Kite bellwether probe runs, cached 60 s (`market_probe.py:75,141-186`). A probe hit flips the result to open.

#### Holiday and special-session sources
- Holiday set `fetch_holidays` (`backend/brokers/broker_apis.py:2865-2940`), four tiers: in-process store, `_HOLIDAY_CACHE`, `market_holidays` table, NSE `holiday-master?type=trading` (`broker_calendar.py:29-69`). The NSE feed segment map is NSE/BSE to CM, NFO to FO, CDS to CD, MCX to COM (`broker_calendar.py:15-22`); BFO, BCD and NCO are not in the map and fall back to CM.
- MCX evening-closed holidays: COM entries with `evening_session == "Closed"` become zero-width `market_special_sessions` rows (`exchange='MCX'`, `source='nse_auto'`), via `_fetch_mcx_evening_closed_dates` (`broker_calendar.py:97`), upserted from `_task_holiday_refresh` (`bt/data_refresh.py:~290-300`).
- Special sessions: table `market_special_sessions`, primary key `(exchange, date, start_time)` (`backend/api/models_sys.py:571`); `fetch_special_sessions` at `broker_apis.py:2567`, cached per IST date. A boot seed inserts NSE 2026-11-08 14:20-15:40 and MCX 14:20-15:30 "Diwali Muhurat" (`backend/api/database.py:734-790`). Same-day DB edits take effect only after the next daily refresh or a restart (`docs/reference/market-hours-calendar.md:91`).
- `docs/reference/market-hours-calendar.md` is mostly accurate; stale: line numbers for `broker_apis.py` (code moved to `broker_calendar.py`), and it names a `_handle_close_settled` handler (real function: `_snapshot_close`).

#### CDS and BCD by path
| Path | CDS / BCD behaviour |
|---|---|
| Order and agent gate (`currency_hours`) | 09:00-17:00. `_symbol_exchange_open` reads `cds_open` (`backend/api/algo/agent_engine.py:426-431,1419-1425`); `/api/market/status` carries `cds_open` (`backend/api/routes/market.py:48,322-339`) |
| Lifecycle (`cds` entry copied from equity) | 09:15-15:30, so `cds:close` fires about 15:31 while the order gate keeps CDS open to 17:00 |
| `exchange_schedule` | CDS rides the `NON-MCX` gate (08:00-15:30). BCD is in no gate (fail-open) |

### B.2 The two calendars (old section 1 findings and old 16.1)

#### B.2.1 Two systems and the BCD/NCO gate gap (first-pass findings 1 and 2)

1. **Two independent "is the market open" systems exist and they disagree on holidays.**
   - **YAML calendar: YAML + `market_holidays` + `market_special_sessions` + a Kite probe**, through `is_market_open()`
     (`backend/shared/helpers/date_time_utils.py:424`). It drives the lifecycle, the order gates, the agent flags and
     `/api/market/status`. It is holiday-aware.
   - **Schedule calendar: DB `exchange_schedule`** through `backend/api/helpers/exchange_clock.py`. It drives the end-of-day
     snapshot triggers, the non-MCX unsubscribe, the MCX ticker stop, `closed_hours_or_broker`, `_is_market_day_today`
     and `fix_daily_book_prev_close`.
     - The default rows are weekday-only (Mon-Fri), seeded at `exchange_clock.py:638-663`.
     - A holiday is visible to the schedule calendar only if a date-specific row with `open_time=NULL` exists.
     - The only writers of `exchange_schedule` rows: the exchange_clock seed and migrations
       (`exchange_clock.py:694-748`), the MCX DST `UPDATE` (`backend/brokers/broker_calendar.py:227`) and the
       operator CRUD route (`backend/api/routes/exchange_schedule.py:154`). **No code copies `market_holidays` into
       `exchange_schedule`.**
     - Consequence: on a weekday NSE holiday, the schedule calendar reads "open 08:00-15:30" unless an operator added a date row.
       The 15:31 unsubscribe, the 15:45 snapshot and the 08:00 prev-close job still fire.
2. **BCD and NCO are in no `exchange_schedule` gate.** The seeded `NON-MCX` gate holds `[NSE, BSE, NFO, BFO, CDS]`
   (`exchange_clock.py:641`) and the `MCX` gate holds `[MCX]` (`:653`). `is_exchange_open()` returns True for an
   exchange in no gate (`:297-299`, "Fail-open: unknown exchange"), so on the schedule calendar BCD and NCO always read open. No
   migration adds them. The live DB could differ (unclear from code).

#### B.2.2 Two calendars and nothing syncs them (old 16.1)

| | Schedule calendar: `exchange_schedule` table | YAML calendar: YAML `market_segments` + `market_holidays` + `market_special_sessions` + `market.extra_trading_days` |
|---|---|---|
| Hours | NON-MCX 08:00-15:30, MCX 08:00-23:30 (seed `exchange_clock.py:638-663`) | equity 09:15-15:30, commodity 09:00-23:30 (`backend/config/backend_config.yaml:108-126`) |
| Open/close test | `open <= t < close` (`exchange_clock.py:123`) | `w_start <= t <= w_end`, end inclusive (`date_time_utils.py:487`) |
| MCX close | Row value, DST-synced at 05:30 **only if `source='system'`** (`broker_calendar.py:174,232`) | Always overwritten with the computed DST close (`date_time_utils.py:201`) |
| Consumers | Snapshot trigger (`sc.py:64`), `closed_hours_or_broker` / `_any_segment_open` (`snapshot_gate.py:431,484`), prev_close fix gate (`daily_snapshot.py:561`), NAV target (`post_market.py:746`), ticker stop/unsub (`sc.py:976,1041`), `_is_market_day_today`, `_get_segments` (`market_status.py:16`), conn_service MCX quiet window | Order gate (`orders_place.py:1381`), chase gate (`chase.py:840`), `market_lifecycle._exchange_is_open` (`market_lifecycle.py:688`) which drives `:close`/`:close_settled` snapshots, `/api/market/status`, admin snapshot auto-`market_open`, conn_service ticker verdict |
| Holidays | **No automatic writer.** Only the seed (`exchange_clock.py:748`) and operator POST (`exchange_schedule.py:154`) insert rows | `market_holidays` is NSE-feed driven (05:30) |

Results: (1) a holiday in `market_holidays` is invisible to the schedule calendar; on a weekday holiday with no operator date row the system still treats NON-MCX as open 08:00-15:30 (live broker path, prev_close fix and 15:45 EOD snapshot all run). (2) The two disagree 08:00-09:15 (NSE) and 08:00-09:00 (MCX): exchange_clock says open, the order gate rejects. (3) A Muhurat/special session must be hand-entered in up to three places (`exchange_schedule` date row, `market_special_sessions` row, `market.extra_trading_days` for a weekend). (4) conn_service reads the DB directly (`calendar_gate.py:300-420`) and so differs from the API process caches.

#### B.2.3 Other first-pass findings (3 to 5)

3. **"16:15 / 00:15" is stale text.** It appears only in comments and docstrings: `backend/brokers/kite_ticker.py:745`
   (also "00:30 IST full stop"), `sc.py:52-53,81,169`, `bt/lifecycle.py:67`, `backend/api/routes/positions.py:669-672,
   1522,1601`, `backend/api/routes/holdings.py:87-108`. No `dtime(16, 15)` or `dtime(0, 15)` exists in code. Real code
   uses close + 1 minute for the unsubscribe and ticker stop, and close + 15 minutes for the EOD snapshot. The
   `lifecycle.py:13` docstring says "45-min close_settled"; the code default is 15 (`backend/api/algo/market_lifecycle.py:57`).
4. **MCX agri has no distinct handling.** `grep -i agri` finds only a `# Agri` comment
   (`backend/api/algo/derivatives_symbols.py:210`) and the non-agri close helper. The commodity segment is one window.
5. **No ARQ cron.** `webhook/ramboq_worker.service` runs `run_worker.sh`, which is not in the repo root. The post-market
   "cron" is an asyncio loop (`bg.py:307`, `bt/post_market.py:1176`).

### B.3 Process boot sequence (old section 3)

Litestar `on_startup` order (`backend/api/app.py:830`): `init_db`, `release_stale_sessions_on_boot`,
`_rebuild_broker_connections`, `seed_hedge_proxies`, `exchange_clock_seed_and_warm`, `_start_kite_ticker`,
**`bg_startup`**, `_start_write_queue`, `_start_event_queues`, `_start_log_store`, `_seed_event_agents`.

`bg.on_startup` (`bg.py:235-356`) in order:

| # | Step | file:line |
|---|---|---|
| 1 | `start_persist_flush()` | bg.py:~242 |
| 2 | `_preload_snapshot_sentinels()` restores `_snapshot_fired_today` from `daily_book`; non-fatal on failure | bg.py:247; sc.py:778 |
| 3 | `_session_guard()` runs inline and **blocks startup**: six recovery steps, each in its own try/except (below) | bg.py:252; sc.py:651-743 |
| 4 | `run_prod_live_only_migration()` before any task is created (no-op on dev and after the first prod boot) | bg.py:264 |
| 5 | `app.state.bg_tasks = [...]` creates all tasks at once | bg.py:271-319 |
| 6 | `paper_engine.recover_from_db()` | bg.py:335 |
| 7 | `sleep(3)`, then `recover_live_chases()` | bg.py:345-346 |
| 8 | `bg-paper-chase` (`paper_engine.tick_loop(5)`) created, **unsupervised** | bg.py:350 |

`_session_guard` recovery steps: (a) CloseReset if now >= 08:00 and the `_pcf` marker is not today (sc.py:483);
(b) non-MCX unsubscribe if now >= 15:31 (:506); (c) NON-MCX EOD snapshot (:522); (d) MCX ticker stop (:537);
(e) MCX EOD snapshot, window [snapshot anchor, next day 02:00) (:558); (f) ticker connect if 08:00 <= now < window end (:620).

**Supervision** (`_supervised`, bg.py:210-232): loops forever; on any exception logs `[BG-CRASH]` and restarts after 60 s;
`CancelledError` propagates; **a coroutine that returns normally restarts with zero delay**, so every task must park.
Not supervised: `bg-market` (one-shot) and `bg-paper-chase`. Trade-fill tasks use `spawn_retained(supervised(...))`
(`bt/trade_fill_poll.py:139-145`). Dead code, never scheduled: `_task_nav_compute` and `_task_monthly_statement`
(`bt/post_market.py:139,208`); their work is done by `_task_post_market_cron`. Shutdown cancels all tasks, then
`_DAILY_CONTENT_TASK`, then the executor (bg.py:359-).

#### Per-task start delay after boot
| Task | Delay | Notes |
|---|---|---|
| `bg-market` | 0 | Hydrates the market cache. Spawns the daily-content cycle only if the clock is in 05:30-08:00 (`bt/market_content.py:294-325`) |
| `bg-news-keepwarm` | 0 | Runs once, then sleeps 300 s (`market_content.py:892-924`) |
| `bg-performance` | first fetch after interval x 60 = 300 s | Preloads the DB LKG cache first (`bt/perf_refresh.py:1586,1634`) |
| `bg-expiry` | 0 | See 09:20 row |
| `bg-instruments` | 120 s | `bt/data_refresh.py:52` |
| `bg-chain-instruments` | 10 s | Retries at +30, +60, +120 s while the cache is cold (`data_refresh.py:117-131`) |
| `bg-daily-snapshot` | startup snapshot at once, then a 30 s loop | |
| `bg-sim-cleanup` | 30 s | Purges once at boot (`bt/ops_tasks.py:63`) |
| `bg-mcp-audit-cleanup` | 45 s | Purges once at boot (`ops_tasks.py:111`) |
| `bg-visitor-log` | 60 s | Writes the report to disk once at boot, no Telegram (`ops_tasks.py:150,225`) |
| `bg-sparkline-warm` | startup warm DISABLED (OOM guard); boundary-driven only | `bt/warm_tasks.py:~420` |
| `bg-ticker-watchdog` | first check after 30 s | `bt/ticker_watchdog.py:432` |
| `bg-holiday-refresh` | 0 | If past 05:30 and the `task_markers.holiday_refresh_date` marker is not today, runs the whole 05:30 body immediately (`data_refresh.py:516-523`); otherwise checks whether a P&L sync needs resuming |
| `bg-hedge-proxy-regression` | 120 s | Runs once at boot (`data_refresh.py:677`) |
| `bg-trade-fill-poll` | first sweep after 20 s | `bt/trade_fill_poll.py:131` |
| `bg-trade-fill-reconcile` | 120 s, then every 1800 s | `backend/api/algo/trade_fill_reconcile.py:225,277-283` |
| `bg-open-order-watchdog` | first sweep after 60 s | `bt/order_tasks.py:65` |
| `bg-order-poll` | first sweep after 300 s | |
| `bg-agent-close-auto-release` | first sweep after 30 s | |
| `bg-post-market-cron` | first poll after 30 s | `bt/post_market.py:1192` |
| `bg-purge-persistence` | 180 s, then sleeps to 03:10, **no boot purge** | `bt/retention.py:140` |
| `bg-purge-audit-log` / `visitor-log` / `impersonation-events` / `admin-email-events` | 210 / 240 / 270 / 300 s, purge once at boot | `retention.py:188,235,282,334` |
| `bg-market-lifecycle` | 8 s | `bt/lifecycle.py:34` |
| `bg-closed-hours-refresh` | 120 s | `lifecycle.py:79` |
| `bg-warm-backfill` | 60 s | One-shot per process. If instruments Tier-1 is cold it sleeps 86400 s and `_supervised` re-invokes it (`warm_tasks.py:698-742`) |
| `bg-perf-snapshot` | 120 s | Backfills from disk (`bt/perf_snapshot.py:403`) |
| `bg-purge-perf-snapshots` | 300 s | Purges once at boot (`perf_snapshot.py:454`) |
| `bg-broker-daily` | 0 | Aggregates yesterday's rows at boot (`ops_tasks.py:~296`) |
| `bg-deploy-sync-check` | 120 s | `ops_tasks.py:486` |
| `bg-paper-chase` | after the sleep(3) and recoveries | 5 s loop |

### B.4 One normal trading day, in time order (old section 4)

"poll" = evaluated on a 30 s loop.

| Time | Event / task | What happens | file:line |
|---|---|---|---|
| 00:00-02:00 | session cycle ticks (30 s) | Post-midnight windows for the MCX ticker stop and the expiry-devolve backfill, both for yesterday's session | sc.py:1041-1075,1108-1160 |
| 00:00-00:25 (winter) | MCX close-snapshot | The MCX effective snapshot is close 23:55 + 15 = 00:10 next calendar day. `sessions_with_snapshot_time_now()` checks both today's and yesterday's session and fires `trigger_close_snapshot("MCX")` -> `snapshot_daily_book`. Writes `daily_book`; dedup via `_snapshot_fired_today` | exchange_clock.py:489-532,533-; sc.py:64-100 |
| about 00:11 (winter) | `market_lifecycle` `mcx:close_settled` | Fires once 15 min after `mcx:close` (which fires in the 23:56 minute), even across midnight: `snapshot_daily_book(settled=True)` + `snapshot_sparkline` | market_lifecycle.py:282-300; handlers:46-105 |
| 00:25 (winter) / 00:00 (summer) | Expiry-devolve backfill | Fires at MCX close + 30 min: `run_expiry_devolve_backfill()`, sets the `_edb` DB marker. Skipped if no MCX gate row for the session day | sc.py:1108-1160 |
| 00:30 | `_task_sparkline_warm` "daily-midnight" | `_do_warm("daily-midnight")`: up to 300 symbols registered with the ticker, `warm_sparkline_cache(days=5)`. Skipped if `is_engine_idle()` (dev) or instruments Tier-1 cold (OOM guard) | warm_tasks.py:427-505,330-345 |
| 02:00 | monthly statement (inside `bg-post-market-cron`) | Polled; once per calendar day (`state["monthly_done"]`). Sends unsent LP statements for the prior month. Skipped unless the `mail` capability is on and `notifications.monthly_statement_email` is True (default False) | post_market.py:1081-1147 |
| 02:30 | `_task_hedge_proxy_regression` | Beta regression on active `HedgeProxy` rows older than 7 days. Needs `regression_enabled` and a market-data broker. 1 s per row | data_refresh.py:546-690 |
| 02:30-04:00 | `_run_late_night_once` | Polled. Deletes `app_messages` rows whose `retain_until <= today` | post_market.py:1150-1173 |
| 03:00 | `_task_sim_cleanup` | Purges simulator iterations, events and orders (30 d) | ops_tasks.py:14-75 |
| 03:10 | `_task_purge_persistence_caches` | `ohlcv_daily` (5 y), `instruments_snapshot` (7 d), `intraday_bars` (90 d), `movers_snapshots` (7 d), `algo_events` (30), `algo_order_events` (90), `auth_tokens` (expired 7 d) | retention.py:43-150 |
| 03:15 | `_task_mcp_audit_cleanup` | MCP audit table (90 d) | ops_tasks.py:78-123 |
| 03:20 | `_task_purge_audit_log` | `audit_log` (365 d); 0 disables | retention.py:153-200 |
| 03:25 | `_task_purge_visitor_log` | `visitor_log` (90 d) | retention.py:203-247 |
| 03:30 | `_task_purge_impersonation_events` | 365 d | retention.py:250-297 |
| 03:35 | `_task_purge_admin_email_events` | 90 d | retention.py:300-349 |
| 04:00 | `_task_perf_snapshot` | Runs `scripts/perf_baseline.py`, inserts `perf_snapshots`. Playwright capture only if `perf_snapshot.runtime_enabled` (default False) | perf_snapshot.py:130-420 |
| 04:05 | `_task_purge_perf_snapshots` | 365 d | perf_snapshot.py:426-468 |
| 05:30 | **holiday-refresh wake-up** (`_hr_run_once`) | Spawns content and P&L jobs, loads the open time, refreshes holidays, special sessions and the MCX DST close, warms caches, writes the marker only at the end (note B.4-1) | data_refresh.py:195-545 (body 409-495; catch-up 516-523; loop 531-545); bg.py:287 |
| 05:30-08:00 | holiday retry | A failed or empty exchange fetch retries every 30 min; gives up with a WARNING once hour >= 8 | data_refresh.py:395-418 |
| 05:30-08:00 | `_daily_content_refresh_cycle` | Prod only: Gemini or Claude market summary, news and outlook; digest and give-up alert at 08:00; runs every calendar day (note B.4-2) | market_content.py:780-950; claude_market.py |
| 05:35-09:00 | `_ds_tick_market_status_report` | Polled; once per calendar day, NOT trading-day gated, window [05:35, 09:00) (09:00 = earliest `market_segments` start). Sends the NSE/MCX status report. Guards: `is_engine_idle` (dev), the DB `_msr` marker, the Agent row `market-status-report` active | sc.py:1816-1892 |
| 08:00 | `_task_instruments` | Warms the Kite instruments cache, rebuilds the chain expiries index (NFO, MCX) | data_refresh.py:20-65 |
| 08:00 | `_ds_tick_prev_close_fix` | Fires at `get_nse_open_time()` (default 08:00). Builds the settlement map, `fix_daily_book_prev_close`, writes the `_pcf` marker. Skipped if today's EOD snapshot already fired. Suppressed only if `get_nse_open_time()` is None (holiday override row) | sc.py:934-973 |
| 08:00 | `_ds_tick_draft_sweep` | Polled; once per trading day (`is_trading_day` vs NSE holidays, no broker probe). Deletes `AlgoOrder` rows `mode='draft'`, `status='OPEN'`, created before the 08:00 boundary. Logs a `draft_sweep` alert only when N > 0 | sc.py:1688-1735,1613 |
| 08:00 | ticker connect | Polled; the 08:00-to-window-end tick runs `_ticker_calendar_decide_and_act`. A CLOSED verdict rechecked at most every 300 s; OPEN/UNKNOWN connects | sc.py:1570-1612,1217 |
| 08:00 | `_task_sparkline_warm` NON-MCX-open and MCX-open | Once per day at the gate `hours_start` (08:00 for both) -> `_do_warm` | warm_tasks.py:~485-505 |
| 08:00-12:00 | P&L sync (prod) | Prod only: waits for the pcf marker (12:00 fallback), then Kite console sync, entry-baseline reconcile, tradebook check and Dhan sync (note B.4-3) | pnl_sync_guard.py:25-99; pnl_sync.py:534-674,464-495; data_refresh.py:~436 |
| 08:02 | `_task_chain_instruments` | Warms the NFO/MCX chain cache from the full instruments cache if present, else downloads | data_refresh.py:67-143 |
| 08:00 to MCX close | `_task_performance` | See section B.5. The `open_segments` gate is the 08:00-to-close window, not 09:15 | perf_refresh.py:1586-1752 |
| 09:00 (MCX) / 09:15 (NSE, CDS) | lifecycle `:open` | Open transition detected. **No handlers registered**; only re-arms `_settled_fired` and writes an audit row | market_lifecycle.py:220-250; handlers:179-215 |
| 09:15 | `market-open-nse` cycle agent | `fire_at_time` 09:15 with an always-true `avail_margin` sentinel; cooldown 1320 min; notify only (telegram, ntfy, log) | agent_engine_specs.py:1285 |
| 09:20 | `_task_expiry_check` | Prod only. **Skeleton**: logs one "no broker call" line and sets `_expiry_last_run_date`. Real expiry actions live in the agent engine | post_market.py:45-137 |
| 15:30 | lifecycle `nse:close`, `cds:close` | `_snapshot_close`: `daily_book` snapshot + sparkline snapshot; `nse` only: interim NAV (`_snapshot_nav`) and NSE movers snapshot (`_snapshot_movers`). The CDS entry copies the equity sessions (15:30, not 17:00). State flips when the minute-truncated t exceeds 15:30, so it fires on the first 30 s poll in the 15:31 minute | market_lifecycle.py:535-615; handlers:179-210 |
| 15:31 | `_ds_tick_nonmcx_unsub` | Once per day at NON-MCX close + 1 min. Unsubscribes the non-MCX ticker tokens (no-op in conn-service mode). Reads the NON-MCX gate row, so a weekend gives none | sc.py:976-997,166; kite_ticker.py:742 |
| 15:45 | non-MCX close snapshot | Fires when the effective snapshot time matches the minute (±1) -> `snapshot_daily_book`; also written by lifecycle `close_settled` (upsert, overwrites) | sc.py:64-100; exchange_clock.py:533 |
| about 15:46 | lifecycle `nse:close_settled` (and cds) | `snapshot_daily_book(settled=True)` + sparkline snapshot | handlers:46-105 |
| 15:45 | `_run_strategy_snapshot_once` | Polled; once per **process** per calendar day (in-memory `state["strategy_done"]`, no DB marker) at any time >= 15:45, so a late boot fires immediately. Upserts `StrategySnapshot` per active strategy. **No trading-day gate** | post_market.py:993-1078 |
| 23:00-23:30 | `_task_performance` agent-engine cycle | Continues every 5 min while the MCX gate is open | perf_refresh.py |
| 23:30 (summer) | MCX close | lifecycle `mcx:close` (`daily_book` + sparkline); `_ds_tick_mcx_stop` at 23:31; NAV at 23:45; close summary trigger 23:45 | market_lifecycle.py; sc.py:1041-1074 |
| 23:35 | `_task_visitor_log_daily` | Parses the day's nginx log, upserts `visitor_log` and a markdown report daily. The Telegram `visitor_report` alert is sent only on Sunday. Needs the `visitor_report` capability | ops_tasks.py:136-258,124-133 |
| 23:45 | `_task_broker_issue_daily` | Aggregates `broker_connection_events` into `broker_issue_daily` for today | ops_tasks.py:262-330 |
| 23:45 (summer) | NAV snapshot | `_run_nav_compute_once` target = MCX effective snapshot time = 23:45. `write_nav_snapshot(target_date=today, force=now >= target+10min)`. Writes `nav_daily` and audit `NAV_SNAPSHOT` / `NAV_SNAPSHOT_FAILED` / `NAV_SNAPSHOT_SKIPPED`. If skipped as understated it retries every poll and force-writes after +10 min | post_market.py:746-916,711-743 |
| 23:45 (summer) | MCX close snapshot | Normal MCX gate trigger | sc.py:64 |
| 23:45 (summer) | close summary | MCX only: window trigger to trigger+60 min capped at midnight; sends the summary, then writes the marker (note B.4-4) | post_market.py:529-705; api/helpers/post_market_markers.py:53-62 |
| 23:55 (winter) | MCX close | `mcx:close` fires (about 23:56). `_ds_tick_mcx_stop` at 23:56 | sc.py:1041 |
| 23:59 (winter) | NAV (winter) | `_nav_resolve_clamped_target` returns 23:59 because 23:55+15 crosses midnight (same-day clamp). The force-write cutoff also collapses to 23:59, so the first attempt is forced | post_market.py:711-743,826-829 |
| 23:59 (winter) | close summary (winter) | The trigger is clamped to 23:59; the window is [23:59, 00:00), **one minute wide**. NAV runs before it in the same poll. If the summary is not sent by 24:00 it is missed for the day | api/helpers/post_market_markers.py:53-62; post_market.py:1188-1200 |

**Detail notes for the trimmed B.4 cells** (full original text):

- **B.4-1** (05:30 | **holiday-refresh wake-up**): In order: (1) spawn `_daily_content_refresh_cycle` if the clock is in 05:30-08:00 (dev no-ops); (2) `_spawn_daily_pnl_sync()` (prod only); (3) `exchange_clock.load_today_open_time()`; (4) `_do_all()`: NSE+MCX holiday calendars upserted into `market_holidays`, MCX evening-closed special sessions upserted, MCX DST close time synced to `exchange_schedule`; (5) `warm_special_sessions_cache()`; (6) `_resolve_market_status_today(force=True)`; (7) token refresh for Kite/Dhan/Groww only when `RAMBOQ_USE_CONN_SERVICE` is unset; (8) writes the `task_markers.holiday_refresh_date` marker **only at the end**
- **B.4-2** (05:30-08:00 | `_daily_content_refresh_cy): Prod only. Gemini market summary + news refresh + outlook. With Claude primary on, the Gemini attempt waits for a Claude row until 06:45 (polls every 60 s). Unfinished passes repeat every 30 min. Give-up at hour >= 8 or on quota publishes a deterministic digest + a give-up alert. News retention purge each pass. Writes `MarketReport`, news/outlook tables, `task_markers.daily_content_*`. Runs every calendar day incl. weekends
- **B.4-3** (08:00-12:00 | P&L sync (prod)): Spawned at 05:30. `wait_for_session_roll` polls every 60 s, proceeds once the `_pcf` marker equals today; if absent by 12:00 logs CRITICAL and proceeds anyway. Non-trading day goes immediately. Never starts after 22:00. Skipped if the cycle-done marker is today. Cycle: Kite console sync (2700 s timeout), entry-baseline reconcile, tradebook gap check, Dhan sync + derive-pnl (900 s each). Kite retries up to 5 times, 30 min apart. Ends with the staleness check (CRITICAL `pnl_sync_stale` if the Kite marker trails by 3+ weekdays) and writes `task_markers.pnl_sync_cycle_done_date`
- **B.4-4** (23:45 (summer) | close summary): `_run_close_once` (MCX only, `is_enabled('market_summary')`). Window trigger..trigger+60 min capped at midnight. Checks `_market_status_for_segment("commodity")`; not a trading day -> marks done, logs "skipped"; lookup error -> sends anyway. Else fetches holdings/positions/margins (45 s timeouts), `send_summary(..., "close")`, writes `task_markers.close_summary_done_date`, fires an AppMessage

### B.5 Interval tasks (old section 5)

| Task | Cadence | Gating / what it does | file:line |
|---|---|---|---|
| `_task_performance` | 300 s (`performance.refresh_interval`); `_PERF_KICK_EVENT` can wake it early; settings re-read each iteration | Skips if `is_engine_idle()` (non-prod branch with no mode picked) or no segment open (`open_segments` empty: gate window, special-session override, MCX evening-on-holiday rule, `is_market_open` with `exchange=`). When open: fetch holdings/positions/margins, append the intraday equity point (skipped if the simulator is active), run the agent engine `run_cycle` (prod only, skipped under sim), subscribe new book symbols to the ticker, invalidate holdings/positions/funds/orders caches, broadcast WS `performance_updated`. `_perf_send_open_summaries` is a permanent no-op | perf_refresh.py:1586-1752,902-931,275-287 |
| `_task_post_market_cron` | 30 s | Skips if `is_engine_idle()`. Each poll: NAV, close summary, strategy snapshot, monthly statement, late-night cleanup; each once per day | post_market.py:1176-1200 |
| `_task_daily_snapshot` | 30 s | Each poll: `_snapshot_probe_nse_mcx`, prev-close fix (08:00), non-MCX unsub (close+1), MCX ticker stop (close+1), ticker connect tick (08:00..window end), draft sweep (08:00), market-status report (05:35-09:00), expiry-devolve backfill (close+30) | sc.py:1893-1958 |
| `_task_market_lifecycle` | 30 s | `market_lifecycle.poll()` for open/close/close_settled. Fires nothing on a cold start. `close_settled` follows `close` by 15 min | lifecycle.py:10-48; market_lifecycle.py:144-300 |
| `_task_closed_hours_refresh` | 30 min | Only when `is_any_segment_open` is False. Invalidates the raw broker cache (positions, holdings, margins) and the API cache (positions, holdings). Does NOT touch funds | lifecycle.py:51-109 |
| `_task_ticker_watchdog` | 30 s | Skips the whole tick if `ticker_connected_today()` is False (refreshes idle status only). When connected: deferred-recycle consumer, then `is_engine_idle`, then the market-open probe. Started-and-disconnected for 90 s or more -> fail over to another account; per-account cool-off 300 s; no eligible account -> `[TICKER-DEGRADED]`, re-alerting every 1800 s; `[TICKER-RECOVERED]` on reconnect. In conn-service mode only `check_and_heal()` on the mmap reader every 30 s | ticker_watchdog.py:393-487,333-390 |
| `_task_news_keepwarm` | 300 s | Prod only. Re-primes the plain "news" cache key (TTL 360 s); never primes an empty result; runs on weekends and holidays too | market_content.py:892-950 |
| `_task_open_order_watchdog` | 60 s | **No market-hours gate.** Reconciles live `AlgoOrder` OPEN rows older than 5 min | order_tasks.py:12-85 |
| `_task_order_poll` | 300 s | Skips if `is_engine_idle()` or `is_any_segment_open_cached()` False. Retries halt-deferred TP arms, reconciles live OPEN and CANCEL_FAILED orders older than 5 min. Logs `[ORDER-POLL]` | algo/order_poll.py:271-375 |
| `_task_agent_close_auto_release` | 30 s | **No gate.** Each iteration: the AGENT_CLOSE/EXPIRY_CLOSE/agent_order auto-release sweep; stuck-OPEN agent-close recovery; halt-deferred live-chase recovery | order_tasks.py:593-672 |
| `_task_trade_fill_poll` | 20 s | Prod only, skipped if `is_engine_idle()`. While `is_any_segment_open_cached()` polls every account's `trades()` (Groww fills derived from the cached order book). After close: 7 tail sweeps (~2.5 min) then skips. Writes `trade_fills`. WARNING once per 10 min per account | trade_fill_poll.py:12-145 |
| `_task_trade_fill_reconcile` | 1800 s | Prod only. Runs only when the Kite Console "synced through" marker is newer than the done marker | algo/trade_fill_reconcile.py:225-289 |
| `paper_engine.tick_loop` | 5 s | No gating. `step()` in the executor | algo/paper.py:271-288 |
| `_task_deploy_sync_check` | 15 min | Compares local HEAD with origin; skipped if the local branch differs from `deploy_branch`. After divergence persists past 10 min fires one `deploy_out_of_sync` alert | ops_tasks.py:466-548 |

### B.6 Market open and close by segment, and the event reaction (old section 6)

#### Market-cycle event dispatch
- **Detector:** `MarketLifecycle.poll()` (`backend/api/algo/market_lifecycle.py:144`), driven by `_task_market_lifecycle` (`bt/lifecycle.py:10-48`): 8 s startup sleep, then every 30 s; registered at `bg.py:313`.
- **State machine:** state keyed per lower-case exchange: `nse`, `mcx`, and a synthesized `cds`. The first poll only seeds state and fires nothing (`:236-241`). `closed->open` fires `<x>:open` (`:243`); `open->closed` fires `<x>:close` (`:256`) and records `last_close_at`. `<x>:close_settled` fires once the exchange is still closed and `now >= last_close_at + offset` (`:290-325`); skipped if it reopened. State is restored from the `market_lifecycle_events` table on restart with a 26 h lookback (`:380-460`). A restart inside that window that finds `open` with no `close` replays the `close` late, by design (`:432-457`, GAP-01), while a late restart never fires a stale settled event. An audit row is written per fired event.
- **Handlers** (`backend/api/algo/market_lifecycle_handlers.py`): `{nse,mcx,cds}:open` has **zero handlers** (`:192-206`, audit-only; no agent trigger consumes lifecycle events). `:close` runs `_snapshot_close` (`snapshot_daily_book(settled=False)` for all accounts + `snapshot_sparkline`) (`:46-100,193`). `:close_settled` runs the same with `settled=True`, upserting over the close rows (`:194`). `nse:close` only: `_snapshot_nav` (`write_nav_snapshot`, interim) and `_snapshot_movers` (`_force_movers_snapshot`) (`:200,206`).
- **Timing derived from code:** NSE close about 15:31:00-15:31:30, settled about 15:46. CDS same (copies equity). MCX summer: close about 23:31, settled about 23:46. MCX winter (today): close about 23:56, settled about 00:11; `snapshot_daily_book` default date uses `session_date_of` (08:00 IST boundary) so a post-midnight write is attributed to the prior session (`backend/api/algo/daily_snapshot.py:797-840`, `expiry_freeze.py:180-196`). Special sessions use a half-open test, so the close fires at the end minute itself.

#### Per-segment table (times IST)
| Segment / exchanges | Open | Close | Settlement / snapshot | Pre-open pin | At close |
|---|---|---|---|---|---|
| NSE, BSE (equity) | 09:15 (YAML `:112`); DB gate says 08:00 (`exchange_clock.py:643`) | 15:30, inclusive through the end minute | close snapshot 15:45; lifecycle close ~15:31, settled ~15:46 | lifts at 09:15 | `nse:close`: daily_book, sparkline, NAV, movers; non-MCX unsub 15:31; closed-hours routes serve snapshots |
| NFO, BFO | 09:15 | 15:30 | same as NSE; BFO is in the `NON-MCX` gate | same | same; expiry agents use `NFO` |
| CDS | order gate 09:00 | order gate 17:00 | lifecycle close ~15:31 / settled ~15:46; `NON-MCX` gate 15:30 / 15:45 | `cds:open` 09:15, no handlers | `cds:close` repeats the full `snapshot_daily_book` |
| BCD | 09:00 | 17:00 | in no `exchange_schedule` gate: schedule calendar fail-open | | |
| MCX non-agri (GOLD, CRUDEOIL ...) | 09:00 (YAML `:122`); DB gate 08:00 | 23:30 under US DST, 23:55 in winter (`derivatives.py:178`) | close snapshot = DB close + 15 (23:45 or 00:10 anchored to the session date); lifecycle close ~23:31/23:56, settled ~23:46/00:11 | lifts at 09:00 | `mcx:close` snapshot; MCX ticker stop at DB close + 1; closed window 23:31 (winter 23:56) to 08:00: ticker quiet |
| MCX agri | **unclear**: no agri-specific hours or close in code | | | | |
| NCO | 09:00 (commodity segment; `exchanges.py:101`) | 23:30 / 23:55 | not in the MCX gate (finding 2) | | |

The DB gates open at 08:00, which is the broad broker-connectivity window (docs: 08:00-23:31; `bt/market_status.py:19-50`).

#### Cycle agents seeded for the market windows (`backend/api/algo/agent_engine_specs.py`)
Cycle agents are evaluated by `run_cycle` using tokens from `_ae_segment_flags` (`agent_engine_windows.py:225-363`), not the lifecycle events. `event_agents.py` agents are `kind='event'`, matched per new log record, with no cooldown, and are not market-cycle driven.
Token semantics: `minutes_until_{p}_close` is None while closed; `minutes_until_{p}_open` is 0 once open, None after close; `minutes_since_{p}_open` is 0 while closed. On a holiday with `evening_open_on_holidays`, `open_time` is anchored to 17:00 (`:341-346`). `run_cycle` runs only when `any_market_open = nse_open or mcx_open` (`agent_engine.py:2420-2422`); `schedule="market_hours"` agents are skipped when no market is open (`agent_engine_cycle_gates.py:10-23`); `schedule="always"` agents are not gated; `schedule="never"` is always skipped.

| Slug | Line | Trigger | Schedule / cooldown | Action |
|---|---|---|---|---|
| `market-open-nse` | 1285 | `fire_at_time` 09:15 + always-true `avail_margin` sentinel | always / 1320 min | notify only (telegram, ntfy, log) |
| `market-preclose-mcx-v2` | 1306 | `minutes_until_mcx_close <= 30` | always / 1320 | notify only; email opted out in `alert_routing` |
| `market-preclose-nonmcx` | 1366 | `minutes_until_nse_close <= 30` and `is_nse_expiry_today == 0` | always / 1320 | notify only |
| `market-status-report` | 1427 | fire_at 05:35 but `schedule="never"`; the real trigger is `_ds_tick_market_status_report` | never | `send_market_status` |
| `expiry-day-{mcx,nse}-morning-preview` | 1050 / 1080 | exchange expiring exactly today and `minutes_since_open >= OPEN_BUFFER_MINUTES = 5` (`grammar_tokens/metric_is_expiry_morning_preview_window.py:52`) | always / 1320 | notify only |
| `expiry-day-{mcx,nse}-preclose-alert` | 816 / 848 | `is_{mcx,nse}_expiry_preclose_alert_window`, `ALERT_LEAD_MINUTES = 65` (`metric_is_expiry_preclose_alert_window.py:134`) | always / 30 | notify only |
| `expiry-day-mcx-itm-auto-close` | 880 | `is_mcx_expiry_preclose_close_window`, `CLOSE_LEAD_MINUTES = 60` (`metric_is_expiry_preclose_close_window.py:25`) | always / 15 | `expiry_auto_close` (MCX), `trade_mode=live`; orders HELD by default (`HoldCategory.EXPIRY_CLOSE`) |
| `expiry-day-nse-itm-auto-close` | 949 | `is_nse_expiry_preclose_close_window` (60 min) | always / 15 | `expiry_auto_close` (NFO), HELD by default |
| `expiry-nfo-risk-alert` / `expiry-mcx-risk-alert` | 674 / 699 | `is_{nse,mcx}_expiry_today == 1`, suppressed when `minutes_until_{nse,mcx}_close <= 65` | market_hours / 240 | notify only |
| `expiry-day-positions-alert` | 526 | `days_until_expiry <= 1.5` | market_hours / 180, status inactive | notify only |
| `exit-tp-short-option-90` | 1212 | `short_option_gain_from_entry_pct >= 90` | market_hours / 0, `require_release`, `release_timeout_minutes` 5 | `close_position`, HELD |

The loss agents (`loss-*`, line 42 onward) use `_LOSS_AGENT_DEFAULTS` (`:482`) with `schedule="market_hours"`; their conditions were **not reviewed**.
Hold gate and release: the release switch is the setting `hold.expiry_close_released`, default held (`backend/api/algo/order_hold_gate.py:10,37-47`). A hold carries a snapshotted `auto_release_at` (`order_hold.py:86-111`); `_task_agent_close_auto_release` scans every 30 s (`order_tasks.py:~596-640`); the kill switch is `agent.status != 'inactive'`. On expiry day the 65-minute alert, the 60-minute close and the 5-minute hold timeout are all relative to that exchange's own close (the MCX DST-aware value).

### B.7 Broker layer, ticker, snapshots and schedulers outside the API (old section 7)

#### Broker layer and ticker (`backend/brokers/service/app.py` unless noted)
| Mechanism | Time / rule | Citation |
|---|---|---|
| Quiet window start | `t >= MCX close_time + 1 min` (23:31, or 23:56 in winter) | calendar_gate.py:296-298 |
| Quiet window end | `t < MCX gate open_time` (08:00) | calendar_gate.py:298 |
| Bounds source | `exchange_schedule` MCX row for today (override row wins, else the default row). Fallback 08:00 / 23:30 | calendar_gate.py:132-133,167-254 |
| Nightly cycle task | `_task_daily_ticker_cycle`: 60 s startup sleep, then every 30 s. If quiet, `_disconnect_ticker_for_quiet_window` (`disconnect_keep_reactor`, no reactor stop). **No per-day dedup** | app.py:1144,1205,1214,985-1036 |
| Morning restart | Once per day when `open_t <= now < open_t + 5 min` (08:00-08:05), only if `conn_should_attempt_connect()`. `_preresolve_morning_creds` then `_restart_ticker_for_new_day` | app.py:1217-1236 |
| Watchdog | Every 30 s (`app.py:652`). Phase 1 (not started): skip in the quiet window, skip on a calendar-closed day (`app.py:~720-735`). Phase 2b: if `any_segment_open_now()` is false, reset the unhealthy counter and idle (`app.py:749`), so no failover at close | app.py:606-830 |
| Calendar verdict | Tri-state: special-session row open, then extra trading day, then holiday set, then evening-open on a weekday. Unknown counts as open | calendar_gate.py:337-433 |
| Boot inside the quiet window | Skips the inline connect | app.py:347-353 |
| Token prewarm | Kite: only 06:00-06:14 (`now_ist.hour == 6 and minute < 15`). Dhan: age > 22 h. Groww: when expired | app.py:840-957,872 |
| Login cool-off (Kite) | After a failed login: 120, 240, 480, 960, 1800 s (`exponential_backoff_seconds(streak-1, base=120, cap=1800)`); state persisted in a file (`_KITE_LOGIN_COOLOFF_PATH`); alert at `cooloff_s >= 1800` | connections.py:710,54,769 |
| Login cool-off (Dhan) | Flat 120 s, persisted | connections.py:44,685-690 |
| Heartbeat | Every 90 s after a 30 s startup sleep; skips accounts in login cool-off | app.py:383-486,425,486 |
| Non-MCX unsub | `_ds_tick_nonmcx_unsub`: once per day at NON-MCX close + 1 min; reads the NON-MCX gate row (weekend: none, returns); `_snapshot_unsub_nonmcx` then `KiteTicker.unsubscribe_non_mcx()` | sc.py:976-997; kite_ticker.py:742 |
| MCX ticker stop | `_ds_tick_mcx_stop`: DB MCX close + 1 min (23:31 / 23:56 winter). A 00:00-02:00 post-midnight guard uses the prior day | sc.py:1041-1066 |
| Main-API ticker restart tick | `_ds_tick_ticker_restart`: in `[08:00, _ticker_window_end(today))`, once a day, calendar-gated | sc.py:1570-1600 |
| Ticker window end | DB MCX close, else `mcx_non_agri_close_time`, else 23:30 | sc.py:1000-1030 |

#### Snapshots, prev_close, Day P&L, simulator
- **EOD close snapshot:** trigger `exchange_clock.sessions_with_snapshot_time_now(tolerance=1)` (`:533-600`), a +-1 minute match to the derived close+15 time, anchored to an absolute datetime for today's and yesterday's session. Dedup `_snapshot_fired_today[gate]` is set **only on a clean run** (`sc.py:21,64-100,137-170`); a run with per-account errors retries on the next 30 s tick. Rows with `session_name == "settlement"` are skipped; no settlement pass exists. **No holiday guard on this path beyond the `exchange_schedule` date rows (finding 1):** on a weekday holiday with no override row the 15:45 and 23:45 triggers still fire.
- **Settlement `ltp`:** the `daily_book.ltp` column holds the close snapshot value; the `settled=True` rewrite at +15 overwrites it with the broker's adjusted close. Settlement snapshots never touch `prev_close` (`docs/reference/market-hours-calendar.md:35-46`).
- **08:00 job:** `_ds_tick_prev_close_fix` (`sc.py:934-975`) fires when `now >= get_nse_open_time()` (today's NON-MCX `open_time`, 08:00 by default, None on a date-override holiday; `exchange_clock.py:188-216`). Skips if the shared marker `_pcf_marker_date()` is today, or if `_pcf_eod_already_fired_today` (so a late catch-up never overwrites that day's EOD `ltp`). Else builds a settlement map from broker `close_price`, calls `fix_daily_book_prev_close` (`daily_snapshot.py:561-730`). New-session mode (now >= open) sets both `ltp` and `prev_close` to the close price; overnight mode (now < open) fixes only rows where `prev_close` is about equal to `ltp`. It returns 0 on a non-trading day via `_is_market_day_today()` (`daily_snapshot.py:590-595`), which is the schedule calendar and therefore holiday-blind.
- **Session date:** the 08:00-08:00 IST boundary is `session_date_of` (`expiry_freeze.py:180-196`); the positions SQL mirrors it with an 8-hour shift (`backend/api/routes/positions.py:388-390`). Closed-hours snapshot cutoffs are weekday-aware (`positions.py:655-690`): Mon-Fri uses tomorrow midnight, Saturday 02:00 (to include MCX settlement), Sunday Saturday 02:00.
- **Pre-open pin:** `is_segment_pending_open` (`backend/api/helpers/snapshot_gate.py:249`) is true while the segment's own session has not opened today. Opening time from `_segment_today_open_time` (`:126`): a real special-session start wins and a zero-width row means never opens (`time.max`); a holiday gives 17:00 on a weekday with `evening_open_on_holidays`, else `time.max`; otherwise the earliest configured window start, DST-aware. Positions and holdings then show `last_price = prev_close` with zero day change, `price_source = 'pending_open'`.
- **Paper positions:** Day P&L baseline is rebuilt from fills before today's 08:00 IST boundary (`backend/api/algo/paper.py:1236-1250`).
- **Simulator:** its agent context uses a scenario `market_state` and ignores the wall clock (`backend/api/algo/sim/driver.py:1870-1882`). The only wall-clock gate is `_market_hours_block_check` (`backend/api/routes/simulator.py:194-250`), off by default; it returns 409 when a segment from `_get_segments()` is open. No daily wall-clock reset of simulator or execution-mode state was found.
- **Agent pnl history:** `session_start` wipes `pnl_history` when the session date changes (`agent_engine_pnl_history.py:45-110`).

#### Schedulers outside the API
| Where | Time | What | Citation |
|---|---|---|---|
| launchd `com.ramboq.hygiene` (`scripts/com.ramboq.hygiene.plist`) | every 900 s; due when IST >= 01:30 and no done-marker for the IST date | `scripts/hygiene/run.sh`. Not auto-loaded; installed by the operator. Stages 0-8; weekly stage on Sunday | run.sh:4-24; hygiene.yaml:3-4 |
| launchd `com.ramboq.nightly-e2e` (legacy) | every 900 s; self-gates to IST 03:00-03:14, once per IST date | `scripts/nightly_e2e_runner.sh` | nightly_e2e_runner.sh:9-11,55; plist:22 |
| launchd `com.ramboq.claude-market` | `StartCalendarInterval` 05:45 (plist comment says "local (IST)") | `scripts/claude_market_agent.sh`; Gemini backup after `market.claude_wait_until_ist` (06:45) | plist:8-9 |
| TLM cron | Documented only, not installed from the repo. Two conflicting examples: 10:33 UTC weekdays (labelled 4:03 PM IST) and 03:15 UTC weekdays (labelled 08:45 IST) | `docs/guides/TLM_GUIDE.md:175-209`, `tools/tlm/README.md:173-190` | |
| `scripts/kite_console_pnl_sync.py` | "Invoke via cron (operator-managed)"; no time given | | kite_console_pnl_sync.py:12-24 |
| systemd units | `ramboq_api`, `ramboq_conn`, `ramboq_dev_api`, `ramboq_worker`, `ramboq_hook`, all `Restart=always`; no timers in the repo | `webhook/*.service` | |
| `webhook/deploy.sh` | Push-triggered via the webhook, `flock -w 900`. **No market-hours deferral** (grep finds nothing). Restarts `ramboq_conn` only when conn-layer code changed | deploy.sh:31,233-290,357-376 | |
| certbot | systemd `certbot.timer` | docs/deployment.md:216-218 | |

### B.8 Weekend, holiday and special-session behaviour (old section 8)

*This table answers: how each calendar and the ticker behave on a weekend, holiday or special session.*

| Case | YAML calendar (`is_market_open`: lifecycle, order gate, agent flags, status) | Schedule calendar (`exchange_schedule`: EOD snapshot, unsub, stop, closed-hours gate) | Ticker (conn_service) |
|---|---|---|---|
| Weekend (Sat/Sun) | Closed. MCX evening-open applies only to a weekday holiday (`date_time_utils.py:498`). A probe can flip it open. No lifecycle transitions while state stays closed; a Friday close fires once | Weekday filter excludes it: no rows, so no snapshots, unsub or stop. `_is_market_day_today()` is False | `conn_should_attempt_connect` false; watchdog skips connect; an already-live ticker is only disconnected by the quiet window |
| Weekday NSE holiday | NSE closed all day. MCX judged on the MCX holiday list: if not on it, trades normally; if on it, opens 17:00 unless an evening-closed zero-width row exists | Reads open 08:00-15:30 unless an operator date row exists: the 15:45 snapshot, 15:31 unsub and 08:00 prev_close job still fire | `_segment_verdict` open if MCX evening-open applies, so the ticker stays connected for the evening |
| Weekday MCX holiday, evening open | Open from 17:00 to the DST-aware close; morning closed | Reads open 08:00-23:30 | Open |
| Special session (e.g. Muhurat) | The row overrides everything: open only in `[start, end)`; zero-width = closed all day | An `exchange_schedule` row is needed separately; not automatic | Special row with `start != end` counts as open |
| `market.extra_trading_days` date | Treated as a trading day | Not consulted (no `exchange_schedule` row) | Open (`calendar_gate.py:337-361`) |

Task-level behaviour:
- **Follow the calendar:** `_task_performance` (loop runs, skips fetch and engine when `open_segments` is empty); `order_poll`, `trade_fill_poll`, `closed_hours_refresh` (cached segment-open check); lifecycle (no events while closed); draft sweep (`is_trading_day`); non-MCX unsub, MCX stop, close and snapshot triggers (need an effective gate row); ticker connect (a CLOSED verdict skips, rechecked every 300 s); the startup snapshot (`_ds_startup_snapshot` skips when the session date is not a trading day, or when NSE or MCX is open).
- **Run regardless of the calendar:** the 05:30 holiday refresh, daily-content cycle, 05:35 market-status report, instruments 08:00/08:02, hedge-proxy 02:30, all retention/cleanup tasks, perf snapshot 04:00, visitor log 23:35, broker-daily 23:45, `news_keepwarm`, `open_order_watchdog`, `agent_close_auto_release`, paper tick, `deploy-sync`.
- **Quirks:**
  - Prev-close fix: `get_nse_open_time()` returns 08:00 when there is no `exchange_schedule` row (a plain weekend), so the tick appears to fire on weekends at 08:00 and is suppressed only by a holiday override row (None) (source comment `sc.py:1662`). `fix_daily_book_prev_close` returns 0 on weekends and override holidays (settled by the cross-check: `daily_snapshot.py:593-595`, `api/helpers/exchange_clock.py:437-455`); on a weekday holiday with no override row it runs, and the marker is still written.
  - NAV: `_run_nav_compute_once` has no trading-day gate. On a weekend or MCX holiday it falls back to the NON-MCX effective snapshot time (15:45), then 16:00, so it may write a NAV row on non-trading days. `write_nav_snapshot` writes a clean compute on any day; carry-forward applies only when understated (`nav_phases.py:760-763`; settled by the cross-check).
  - Strategy snapshot: no trading-day gate (15:45 daily).
  - Close summary: gated by `_market_status_for_segment("commodity")`; skipped on an MCX non-trading day unless the MCX evening opens on a holiday (`evening_open_on_holidays: true`), in which case it is sent.
  - Sparkline warm: boundary times come from `_get_segments()`; on a weekend `_effective_gate_rows` returns `[]`, so the hardcoded fallback applies and the 08:00 warms are still scheduled (inferred, not proven).
  - P&L sync: spawned at 05:30 every day (prod); on a non-trading day the session-roll gate is "go", so it starts right away; on a trading day it waits for the `_pcf` marker.
  - Visitor Telegram alert: Sunday only. Monthly statement: processed daily at 02:00; effectively only the first run after a month roll sends.
  - Holiday-calendar fetch failures retry every 30 min until 08:00.
- **MCX evening on an equity holiday:** `is_market_open` treats the holiday as open from 17:00; the performance loop, lifecycle (`_enumerate_exchanges` / `_exchange_is_open`) and closed-hours skip loops therefore run in the evening. The nightly MCX snapshot and NAV use the MCX gate rows; on that day the MCX row is a holiday override with no close time, so those triggers are suppressed (`_effective_snapshot_time` returns None).
- **Special sessions:** a `market_special_sessions` row supersedes holiday and regular-session rules; the segment status cache (`_resolve_segment_status_today`) uses the special start and end; the holiday refresh runs `warm_special_sessions_cache()` at 05:30; the cache is resolved once per day, so a row added after the first resolve is not seen by the cached closed-hours loops (`order_poll`, `trade_fill_poll`) until the next day or a restart (`bt/market_status.py:~255`). `_snapshot_probe_nse_mcx` follows `exchange_schedule` overrides, including an explicit `snapshot_time`.
- **Dev branch** (`deploy_branch != main` or `is_engine_idle()`): `bg-expiry` loops forever sleeping 300 s; the daily content cycle, `news_keepwarm`, P&L sync, trade-fill poll and reconcile, and the agent engine do nothing; `post_market_cron`, `order_poll`, the performance fetch and sparkline warm skip when idle.

---

## Part C - Prices at close

*In plain words: where the closing price comes from, what the code does with it, and what breaks if it is not updated.*

### C.1 Closing, settlement and auction price timelines, NON-MCX vs MCX (old section 12b)

*Its gap list (G1-G15) is kept in F.3 and merged into the register.*

Legend: **CODE** = verified at file:line. **RULE** = real-exchange rule, not from code. **UNCLEAR** = not provable from the repo.

**Headline (grep-verified):** the code never uses an exchange-published BHAV, DSP or closing-price file. Every close, settlement and
auction-related price comes only from the Kite broker API (positions/holdings `last_price` and `close_price`, quote `ohlc.close`).
No code handles NSE pre-open order matching, an indicative price, a closing auction, the 15:40-16:00 post-close session, or
circuit-limit/price-band on prices. Pre-open is handled only by pinning `last_price` to `prev_close` until the segment's configured open.
"BHAV" appears only in comments (`daily_snapshot.py:118-121`, `sc.py:783,1901,1915`, `CLAUDE.md:490`); "auction" only as an order variety and the Muhurat comment (`database.py:750`).

#### A. NON-MCX (NSE, BSE, NFO, BFO, CDS, BCD)
| Clock | Exchange event | Price produced | What our code does | file:line | Gap |
|---|---|---|---|---|---|
| 08:00 | CODE: NON-MCX gate opens; `fix_daily_book_prev_close` fires at the first 30 s tick at/after open | Kite positions/holdings `close_price` (renamed `prev_close`) | `_build_settlement_map` keeps only entries with close > 0 (holdings override positions), then UPDATEs today's `daily_book` rows: `prev_close = ltp = close_price`. Once-per-day marker. Fallback to yesterday's `daily_book.ltp` only if the map is empty or raises | `sc.py:341-366,934-975`; `daily_snapshot.py:561-690` | GAP-02 (old G1), GAP-59 (old G2), GAP-59 (old G10) |
| 09:00-09:08 | RULE: NSE cash pre-open order collection. CODE: no handling | Indicative equilibrium price (RULE); whether Kite shows it is UNCLEAR | Rows whose segment is not yet open are pinned: `last_price = prev_close`, pnl/day change 0, `price_source=pending_open`. Equity segment opens 09:15 in config, so the pin holds 09:00-09:15 for NSE, BSE, NFO, BFO, CDS, BCD | `backend_config.yaml:108-126`; `snapshot_gate.py:249-327`; `positions.py:1650-1740`; `holdings.py:541` | GAP-31 (old G5), GAP-66 (old G6) |
| 09:08-09:15 | RULE: order matching, equilibrium open price, buffer. CODE: none | Open price fixed (RULE) | Same pin. No tick, depth or `ohlc.open` consumed; ticker mode is MODE_LTP only | `kite_ticker.py:355,1180,1205` | GAP-31 (old G5) |
| 09:15 | Continuous session opens (code and rule agree) | Live LTP | Pin lifts. `_override_stale_close_from_snapshot` sets `prev_close` from `daily_book.ltp` (cutoff = last 08:00) and recomputes day change | `snapshot_gate.py:249`; `positions.py:1575-1648`; `holdings.py:430` | GAP-18 (old G3) |
| 09:15-15:30 | Continuous trading | Ticks (last_price only); REST quote carries ohlc | `ohlc.close` is read as the prev-close lookup, `close_price` as fallback, for backfilling missing values | `broker_apis.py:2145-2170` | |
| 15:30 | RULE: session ends. Cash close = VWAP of last 30 min; futures daily settlement price; options valued at the close. Published some minutes later (exact time UNCLEAR) | | Lifecycle poll (30 s) fires `nse:close` / `cds:close`: `snapshot_daily_book(settled=False)`, sparkline, interim NAV, movers. Prices are whatever Kite returns at that moment | `market_lifecycle.py:256-278`; `market_lifecycle_handlers.py:46-96,189-196` | GAP-18 (old G4) |
| 15:31 | CODE: non-MCX ticker tokens unsubscribed at close + 1 min (direct-ticker mode only; no-op in conn-service mode). Includes CDS/BCD, which trade to 17:00 (RULE) | | | `sc.py:166-190,498-520`; `kite_ticker.py:742-770` (docstring says "16:15", stale) | GAP-17 (old G7) |
| 15:40-16:00 | RULE: NSE cash post-close session, trades at the closing price. CODE: none | Close price itself does not change | No ticks consumed | n/a | GAP-47 (old G8) |
| 15:45 | CODE: `close_settled` fires at close + 15 (`settled_offset_min`); the exchange_clock gate snapshot (close + 15) also fires; second overwrites first by UPSERT; `settled=True` stored in `payload_json.snapshot_extras` | `last_price` as Kite returns it; `snapshot_extras.close_settled = ohlc.close` | Writes `daily_book.ltp` = broker `last_price` (fallback `close_price`/`prev_close` if 0). `day_pnl` is None when `close_price == 0` (the "BHAV not yet published" guard). **This `ltp` becomes the next day's `prev_close`** | `market_lifecycle.py:50-56,292-324`; `exchange_clock.py:460-481`; `daily_snapshot.py:93-165`; `daily_snapshot_rows.py:10-58` | GAP-18 (old G4), GAP-48 (old G9), GAP-09 (old G11) |
| 16:00 | RULE: post-close ends; final EOD files published later (time UNCLEAR) | NSE closing price final | No code touch until 08:00 | n/a | GAP-18 (old G4) |
| 17:00 | RULE: CDS/BCD close. CODE: order gating only (`currency_hours` 09:00-17:00); lifecycle `cds` inherits equity 15:30 | | `cds:close` fires 15:30 and `cds:close_settled` 15:45, ahead of the 17:00 close | `backend_config.yaml:133-141`; `market_lifecycle.py:615-628` | GAP-17 (old G7) |
| Closed hours | CODE: reads come from `daily_book` (`closed_hours_or_broker`); cutoff = last 08:00 IST | | Frozen snapshot served; live broker not called | `snapshot_gate.py:484`; `exchange_clock.py:603-625` | |
| Expiry day (F&O) | RULE: final settlement = underlying closing price; ITM options exercised; contract leaves the feed | | `expiry_freeze` defers deletion of expired rows and serves them from `daily_book` until next 08:00. No exchange final-settlement price is fetched | `expiry_freeze.py:1-60,199,438,532`; `pnl_history_dhan.py:226`; `pnl_history.py:900-912` | GAP-30 (old G12) |

#### B. MCX / NCO
| Clock | Exchange event | What our code does | file:line | Gap |
|---|---|---|---|---|
| 08:00 | CODE: same global 08:00 prev-close fix (`prev_close = ltp = broker close_price`) | Same as NON-MCX | `sc.py:934-975` | GAP-02 (old G1), GAP-59 (old G2) |
| 08:00-09:00 | RULE: no MCX pre-open or call auction | `pending_open` pin until the commodity segment opens 09:00 (17:00 on a holiday with evening session) | `snapshot_gate.py:126-216,249-327` | GAP-66 (old G6) (mild) |
| 09:00 to 23:30 / 23:55 | CODE: continuous session; close is DST-aware (23:30 in US DST, 23:55 in winter) | `resolve_dst_aware_sessions` feeds lifecycle `_exchange_is_open`. The `exchange_schedule` MCX seed close is 23:30; the DB row is synced to 23:55 at 05:30 when `source='system'` (`broker_calendar.py:174-250`, `data_refresh.py` ~378, catch-up `:516-523`); residual risk is an operator-edited row or a failed sync (GAP-28) | `derivatives.py:150-178`; `date_time_utils.py:201-246`; `exchange_clock.py:651-663` | GAP-28 (old G13) |
| 23:30 / 23:55 | RULE: session ends; MCX DSP computed from last-30-min prices, published later (time UNCLEAR) | `mcx:close` fires on the transition; EOD snapshot via `_snapshot_close` | `market_lifecycle_handlers.py:189-196` | GAP-18 (old G4) |
| close + 1 | CODE: ticker stops (`_snapshot_stop_ticker` at `_ticker_window_end + 1`). REST still used for the later snapshot | | `sc.py:192-260,537-556`; `calendar_gate.py:125,176-260` | |
| close + 15 (23:45 / 00:10) | CODE: `mcx:close_settled` fires; gate snapshot = close + 15 (winter crosses midnight, `_anchor_snapshot_datetime`); NAV anchored here (~23:45) | `daily_book` EOD upsert with `settled=True` | `exchange_clock.py:484-530`; `market_lifecycle_handlers.py:189-206`; `nav.py:256` | GAP-18 (old G4), GAP-29 (old G14) |
| Holiday evening | CODE: MCX holiday with evening open opens 17:00; a zero-width special row = closed all day | `close_settled` skipped if the exchange reopened inside the window | `snapshot_gate.py:126-216`; `market_lifecycle.py:280-310` | GAP-49 (old G15) |
| Expiry day | RULE: final settlement/DSP; futures may devolve | `expiry_freeze` freezes the row until next 08:00; hardening exists for the 2026-09-29 GOLDM incident; the 2026-11-27 post-close pin incident is fixed | `expiry_freeze.py`; `perf_refresh.py:1318-1335,1550` | GAP-30 (old G12) |
| 00:15 | stale comments only | The 16:15/00:15 "settlement" passes were removed; sessions named "settlement" are skipped | `sc.py:49-100` | GAP-48 (old G9) |

#### C. Price-field glossary
| Field | Meaning | Source | When final |
|---|---|---|---|
| `last_price` / `ltp` (live) | last traded price | KiteTicker MODE_LTP, REST quote, positions | Last trade of the session; behaviour after close UNCLEAR |
| `ohlc.close` (REST quote) | In code: prior-close lookup (`_bmd_extract_lookups`); `daily_snapshot_rows.py:22` labels it "Kite adjusted close (weighted avg last 30 min)" when `settled=True` | Kite quote | Widely reported to be the PREVIOUS session close in Kite (broker behaviour, not provable here) |
| `close_price` (positions/holdings; renamed `prev_close`) | previous-session settlement per Kite BHAV | Kite | `CLAUDE.md:490`: lags to ~08:00 next day |
| `prev_close` (row field) | Day P&L baseline | `_override_stale_close_from_snapshot` from `daily_book.ltp` (cutoff last 08:00), else broker `close_price`; the 08:00 fix writes broker `close_price` | Set 08:00; frozen to next 08:00 |
| `daily_book.ltp` | EOD snapshot LTP, which becomes the next-day `prev_close` baseline | close and close + 15 snapshots | Last write wins (normally close + 15) |
| `snapshot_extras.close_settled` | `ohlc.close` captured only when `settled=True` | Kite | Same as `ohlc.close` |
| `snapshot_extras.settled` | produced by the `close_settled` path | code | Carries no exchange price confirmation |
| `price_source` (`pending_open`, `snapshot_settled`, `snapshot_unsettled`, live) | row tag for the UI | `schemas.py:52-60,230-238`; `positions_pending_open.py:59` | Per row, per request |

### C.2 Closing-price pipeline, end to end (old section 12)

- **Sources:** live ticks via the conn mmap buffer; broker `close_price` via `_fetch_settlement_closes` (`sc.py:338-368`); stored `daily_book.ltp` and `prev_close`.
- **Close snapshot:** triggered by the `<exch>:close` lifecycle event, the 30 s probe, or SessionGuard. It calls `snapshot_daily_book` with `target_date = session_date_of(now)` (`daily_snapshot.py:844-857`).
- **Upsert rules** (`daily_snapshot.py:276-293`): `ltp` keeps the existing value if the new one is 0/NULL, or if the existing row has qty 0. `prev_close` is **never** overwritten by the upsert. `captured_at` is always overwritten.
- **Settled rewrite:** `close_settled` fires at close + 15 min (`settled_offset_min`) and re-snapshots with `settled=True` (`payload_json.snapshot_extras.settled`).
- **08:00 new-session mode:** `fix_daily_book_prev_close` runs only when `_is_market_day_today()` (schedule calendar). It sets `prev_close = ltp = broker close_price` from the settlement map (L627-646), then fills NULL `day_pnl` as `(ltp - prev_close) * qty`. Without a map it falls back to yesterday's `daily_book.ltp` (L673-695).
- **Overnight mode:** only `prev_close` changes, and only where `prev_close` is about equal to `ltp` (epsilon 0.005); `ltp` is untouched (L607-612).
- **Readers:** `_override_stale_close_from_snapshot` (`positions.py:1575`) and `_override_stale_close_for_holdings` (`holdings.py:430`) use `settlement_cutoff_for("NON-MCX")` = the last passed 08:00 IST. Holdings reads `DISTINCT ON (account, symbol) ... captured_at < today_08`. Both recompute `day_change_val`. NavStrip and Pulse consume these. A pending-open pin (`positions.py _pin_pending_open_rows`) holds `last_price = prev_close` before a segment's real open. Closed hours select the latest batch by `MAX(captured_at)` per account; a restart-time live fetch would outrank the EOD row (mitigated by sentinel seeding, `sc.py:798-836`).
- **Freeze:** the 08:00 boundary (`_SESSION_ANCHOR_CUTOFF_TS_SQL`, `positions.py:388`). Expiry-day-final rows follow `expiry_freeze`. `_task_closed_hours_refresh` only busts caches (`lifecycle.py:72-98`).

**When a step is missed:**
| Missed step | Result | Repair |
|---|---|---|
| Late close snapshot | SessionGuard writes it with a later `captured_at` | Automatic |
| Missed 08:00 job | A late restart runs it, unless EOD already fired or any today-dated row exists; then it is skipped and marked done (GAP-59, old D6 and D7) | None automatic once the marker is set; a manual re-run was not verified |
| Empty settlement map | `ltp` and `prev_close` both equal yesterday's close; no retry once the marker is set (`sc.py:970-973`) | None |
| Mid-session restart after 08:00 | The marker plus the EOD guard stop the historic "stomp ltp" bug (`sc.py:371-389`) | |

### C.3 What if the close price is not updated (old section 12c)

Read-only code analysis; no prod logs or DB were reachable, so nothing here is checked against runtime data. Paths under `backend/`.
Money scale of any error below: about the sum over held symbols of (close[D] - close[D-1]) x qty, i.e. one extra session's price move.

#### C.3.1 Central facts (they decide every scenario)
| ID | Fact | Evidence | Why it matters |
|---|---|---|---|
| CF1 | **Live prev_close ignores the `prev_close` column and ignores the 08:00 fix.** Live positions take the latest `daily_book.ltp > 0` per (account, symbol) with `captured_at < last 08:00 IST`; live holdings do the same. `DISTINCT ON ... ORDER BY captured_at DESC`, **no lower date bound** | `routes/positions_snapshot_close.py:241-248`; `positions.py:1518+`; `holdings.py:466-474` | If day D's close row is missing, D+1's live prev_close silently becomes D-1's (or older) `ltp`; Day P&L then covers two or more sessions of move |
| CF2 | Closed-hours readers differ: positions use the `db.prev_close` column directly (the prev_close ~ ltp corruption guard was removed on purpose); holdings use stored `day_pnl` when non-zero, else prev_close, with fallbacks | `routes/positions_snapshot_rows.py:~487-496`; `holdings.py:144-145`; `positions_snapshot_rows.py:18-36` | Wrong prev_close flows straight into positions Day P&L; holdings get some protection |
| CF3 | **`prev_close` is frozen at first insert.** UPSERT keeps it; first value is the broker `close_price` at that moment (a new position gets `avg_cost`). The later `close_settled` rewrite cannot correct it | `algo/daily_snapshot.py:290,226-228,189-192`; `daily_snapshot_rows.py:252-253` | A stale `close_price` at first insert stays wrong for that row |
| CF4 | The snapshot `ltp` is broker REST `last_price` (+ quote backfill), not the ticker tick map | `daily_snapshot_fetch.py:200-244` | A frozen ticker does not directly poison the stored `ltp`; a conn-service outage can still break the REST fetch (CF6) |
| CF5 | **The 08:00 fix is inert (code-proven by the 2026-12-23 cross-check).** `snapshot_daily_book` dates rows with `session_date_of(now)` (8 h shift), so any write before 08:00 is dated the prior session. The fix's UPDATE targets only `date = today` rows (`daily_snapshot.py:639,692`) and is skipped whenever ANY today-dated holdings/positions row exists (`session_cycle.py:468-473`, no account filter, the same row set). So the UPDATE is reached only when its target set is empty, and then updates 0 rows, unless the guard's own query throws (`:474-480`). The marker is written unconditionally (`:956-973`). The comment at `daily_snapshot.py:625` is stale | `daily_snapshot.py:857,639,692,724-726`; `expiry_freeze.py:180-196`; `session_cycle.py:468-473,956-973` | Live prev_close is simply "last pre-08:00 ltp" (matches CLAUDE.md), so this is dead code plus a misleading marker (GAP-02, GAP-59). Side effect: MCX Day P&L is measured against the ~23:45 last-traded price, not the exchange settlement price; the money part belongs to GAP-05 and GAP-18. Optional runtime confirmation: A.4 #1 |
| CF6 | **The snapshot swallows failures, so the retry logic is largely ineffective.** `_safe_fetch` returns `[]` on any holdings error; a positions error leaves `positions=None`. With conn-service or the broker down, `snapshot_daily_book` upserts nothing and returns `errors=[]`; `_snapshot_fire` returns True and the dedup sentinel is set. The lifecycle path `_snapshot_close` swallows all errors and `_settled_fired` is set before dispatch | `daily_snapshot_fetch.py:15-25,223-224`; `daily_snapshot.py:938-941`; `sc.py:146-163`; `market_lifecycle_handlers.py:69-85`; `market_lifecycle.py:~312` | A clean-looking run that wrote nothing; nothing retries |

#### C.3.2 Scenarios
| # | Scenario | Stored data | Readers wrong | Operator warning? | Self-heal | Manual repair |
|---|---|---|---|---|---|---|
| 1a | **No close snapshot for D** (all writers failed or never ran) | No D batch. Live prev_close falls back to D-1 or older (CF1) | Live Day P&L = two or more days of move in positions, holdings, NavStrip, Pulse and loss-guard agents (`perf_refresh.py:126-158`, `auth.py:471-479`, tokens `metric_day_val`/`metric_day_pct`). Closed-hours readers show the D-1 batch. **NAV:** `nav_daily` for D is written from the snapshot reader using D-1 prices with no batch-age check (`nav.py:631-679`) | **None found.** "As of" time exists (`positions.py:609`) but no age threshold; `last_price_stale` and `price_source="snapshot_settled"` are constants (`holdings.py:215-216`) | D+1's own close restores the chain; until then D+1 intraday Day P&L is inflated | C.3.4 below |
| 1b | Ran late | Restart before 08:00: `_ds_startup_snapshot` writes a D-dated row (heals CF1). Restart 15:45-23:59 on D: SessionGuard heals NSE; MCX heals only in [anchor, D+1 02:00). Restart at/after D+1 08:00: startup snapshot skipped while markets open, NSE catch-up needs `now >= 15:45`, so **no catch-up** | Correction (cross-check 2026-12-23, GAP-12): the earlier claim of a startup snapshot at 08:00-09:00 writing a D+1-dated row is withdrawn. From 08:00 to MCX close `nse_open` is true under the schedule calendar (opens 08:00, `exchange_clock.py:638-650`), so `_ds_startup_snapshot` is skipped (`session_cycle.py:904-918`); it can run only between MCX close and 08:00, dated the old session | None | Partial, only in the windows listed | Same as 1a |
| 1c | Partial accounts (one failed) | Per-account batches: that account's rows absent, or the error swallowed (CF6) | Closed-hours reader picks `DISTINCT ON (account)`, so the missing account shows an older batch; total silently mixes days | None. `check_stale_snapshots.py` has a 4-day tolerance | The `accounts=` re-enable refresh writes only if no row exists for the target date (`routes/brokers.py:520-540`): handles a disabled account, not a transient failure | C.3.4 |
| 1d | Ticker/conn-service down at close | REST-sourced `ltp` (CF4); if REST fails, zero rows and a "clean" return (CF6) | Same as 1a/1c. Live: `_override_stale_ltp_from_ticker` shows stale live `ltp` | Ticker/idle badges for live hours only; nothing for the close snapshot | No | Re-run after recovery |
| 1e | Pre-close tick stored (snapshot fires early, e.g. 15:30:00 or MCX 23:30) | `close_settled` at +15 corrects it (`COALESCE(NULLIF(new,0), old)`); if that never ran, `ltp` stays slightly off (tick-sized for NSE, up to a few % for MCX; unclear without data) | D close and D+1 prev_close inherit it | None | Only via the +15 rewrite | Re-run snapshot |
| 2a | 08:00 fix never ran | Per CF5 it mostly updates 0 rows anyway; rows created after 08:00 keep broker `close_price` at first insert | Live readers unaffected (CF1) | None | n/a | None needed in the common case |
| 2b | Fix ran with an EMPTY settlement map | `_build_settlement_map` returns `{}` on exception or 30 s timeout (`sc.py:361-368`); the fix falls back to the latest `date < today` `daily_book.ltp` and sets BOTH prev_close and `ltp` to it (`daily_snapshot.py:673-695`). Marker written regardless (`sc.py:501-503,970-973`) | Only today-dated rows (rare per CF5): `ltp` clobbered with yesterday's value | None | No retry that day | SQL |
| 2c | Fix raised, marker still written | Confirmed: the fix returns 0 (`daily_snapshot.py:724-726`) and `_pcf_mark_done` runs unconditionally | As 2b | None | None until next day | SQL |
| 2d | Skipped by the EOD guard | Intentional (`sc.py:491-499,956-967`) | None by design | WARNING log only | n/a | n/a |
| 2e | Weekday NSE holiday | Tick returns when `open_t` is None (`sc.py:947`); SessionGuard runs the fix when MCX is open; on a full holiday the fix returns 0 (`daily_snapshot.py:593-595`) but the marker is written | Harmless | None | n/a | n/a |
| 2f | Latent contradiction | Fix comment says "fail-open when the cache is empty" (`daily_snapshot.py:592`) but `_is_market_day_today()` is fail-closed (`exchange_clock.py:451-452`): a cold cache returns 0, marker written | Minor given CF5 | None | None | None |
| 3 | Server down through 08:00, restarted 09:20 / 11:00 / 15:00 / next day | 09:20 or 11:00: SessionGuard runs the fix, skipped if any today row exists, else runs and finds nothing (CF5); startup snapshot skipped while a market is open. 15:00: same, 15:45 probe/lifecycle close still runs. After 15:45: SessionGuard fires NSE; MCX in [anchor, D+1 02:00). Next day: nothing recovers D | If D's close was missed and restart was at/after D+1 08:00, then 1a applies | None | Via the D+1 close | C.3.4 |
| 4 | Broker `close_price` stale (BHAV lag) | `prev_close` and stored `day_pnl` are frozen at first insert. Zero `close_price`: holdings `day_pnl = None` (`daily_snapshot.py:118-129`), positions return None (`daily_snapshot_rows.py:137-138`). Stale-but-nonzero: `day_pnl` is simply wrong and never recomputed | Closed-hours positions and holdings Day P&L wrong; live readers unaffected (CF1) | None | Second-pass fallback (`positions.py:1518+`) covers only `prev_close == 0`, not stale non-zero | SQL on `prev_close` |
| 5 | Conn-service/ticker down so live `ltp` is stale at close | As 1d | Live `ltp` shown during the day is stale; Day P&L uses it | Ticker/idle badges apply to live hours only | Ticker reconnects | n/a |

#### C.3.3 Multi-day inheritance
- **Yes.** One missed close for D makes D+1's live prev_close equal D-1's `ltp` (CF1, unbounded lookback): two sessions of move reaching NavStrip, Pulse and loss-guard agents. `_BASELINE_PNL_CTE_SQL` (`positions_snapshot_close.py:80-112`) also falls back to the D-1 batch.
- It ends when D+1's own close lands (that row becomes the latest pre-08:00 row for D+2).
- The 08:00 fallback (`daily_snapshot.py:673-695`) copies "yesterday's ltp" with no date floor, so if it ever runs after a missed D it propagates D-1 as "yesterday".

#### C.3.4 Manual repair options
| Repair | Where | Safe / idempotent? |
|---|---|---|
| `POST /admin/pnl/snapshot` | `routes/admin.py:1196-1250` | **Hazardous.** `captured_at` is now; `target` "today" is the calendar date, not the session date; a past date still fetches today's LIVE book. Run after D+1 08:00, the new batch is invisible to the live cutoff yet becomes the closed-hours "latest". `prev_close` and the `ltp` of qty=0 rows are immutable through the UPSERT (CF3). Safe only before 08:00 on D+1 with `target=D` |
| Re-enable refresh | `routes/brokers.py:520-540` | Writes only when no row exists for the target date; cannot fix a wrong row |
| Fix route | none | No admin route for `fix_daily_book_prev_close` |
| Script precedent | `scripts/repair_nav_daily_weekend_2026_12_21.py` | Exists for NAV only |
| Correct approach | SQL only | `INSERT ... ON CONFLICT` / `UPDATE` with explicit `captured_at` before the next 08:00 IST cutoff and `date` = the session date; not idempotent through the app. Restore `ltp`, `prev_close`, `day_pnl` together and re-run `write_nav_snapshot` for D |

#### C.3.5 Detectors that exist today
**None** for "prev_close ~ ltp for many rows" or "close snapshot missing for D". `scripts/check_stale_snapshots.py` has `MAX_SNAPSHOT_AGE_DAYS = 4` (cannot see one missing day), is referenced only by `tools/tlm/README.md`, and no scheduler was found (unclear whether it runs). The only alerting is ERROR_AGENT's catch-all on `logger.error` (`sc.py:147-152`), which fires only for per-account exceptions, not the swallowed failures in CF6.

**Evidence to collect from prod to confirm CF5:** grep logs for `[PREV-CLOSE-FIX] mode=new-session` and `CloseReset SKIPPED`; run `SELECT date, kind, COUNT(*), COUNT(*) FILTER (WHERE ABS(prev_close-ltp)<0.005) FROM daily_book GROUP BY 1,2`. (SSH to the server is currently blocked from this machine; the operator or a later session must run these.)

*Its candidate defects (C1-C8) are kept in F.4.*

### C.4 Snapshot inventory (old section 13)

*This table answers: which snapshot is written by what, when, under which key, and how it recovers.*

| Snapshot | Writer | Trigger | Dedup key | Readers | Retention | Failure / recovery |
|---|---|---|---|---|---|---|
| `daily_book` holdings/positions/trades/funds (close) | `snapshot_daily_book` (`daily_snapshot.py:797`) | probe, lifecycle close and close_settled, SessionGuard, startup snapshot | `(date, account, kind, symbol)` | positions, holdings, NavStrip, Pulse, LKG | forever (`retention.py:161` comment) | A per-account error is retried on the next 30 s tick inside the window |
| `daily_book` positions_empty marker | `_write_confirmed_empty_marker` (`daily_snapshot.py:509`) | | | `_pcf_eod_already_fired_today` | | |
| `nav_daily` interim | `write_nav_snapshot` via the `nse:close` handler (`market_lifecycle_handlers.py:105`) | 15:31 | `as_of_date` | | forever | Overwritten by the final write |
| `nav_daily` final | `_run_nav_compute_once` | MCX snapshot time, clamped to 23:59 in winter; DB `nav_compute_done_date` | `as_of_date` | | forever | Skipped/forced as in GAP-07 (old D1) |
| Sparkline snapshot | `daily_snapshot.py:1358-1463` (`daily_book kind=sparkline`, account `__firm__`) | close and close_settled handlers | date = `now_ist.date()` (calendar, **not** session) | | | GAP-21 (old D13) |
| `movers_snapshots` | `_force_movers_snapshot` (`watchlist.py:265`) | `nse:close` | `on_conflict_do_update` | | 7 days | |
| `strategy_snapshots` | `_run_strategy_snapshot_once` | after 15:45 | `(strategy_id, as_of_date)`; MEM fire-state | | not seen | Rewritten on restart (GAP-13 (old D5)) |
| Intraday equity points | MEM deque, maxlen 200 (`perf_refresh.py:47`) | each perf cycle | | | lost on restart | |
| LKG caches | `_preload_db_lkg_cache` (`perf_refresh.py:1442`) | seeded from `daily_book` at `_task_performance` start and conn startup | | | | Best-effort |
| `instruments_snapshot` + in-memory cache | `_task_instruments` | startup +120 s and 08:00 | | | 7 days | |
| `market_lifecycle_events` | `_persist_audit_rows` (`market_lifecycle.py:727`) | each fired event | | hydration | ~30 days per the model docstring | **Fire-and-forget**; lost on a DB outage or crash (GAP-01 (old D8)) |
| `perf_snapshots` | `_task_perf_snapshot` | 04:00 | | | purged by `_task_purge_perf_snapshots` | Internals not read |
| Holidays / special sessions / `exchange_schedule` | `_task_holiday_refresh` | 05:30 | upsert | | | Retry every 30 min until 08:00 |
| `MarketReport` / `MarketOutlook` (id=1) | content cycle | 05:30-08:00 | | | | Digest fallback only if the process is alive after 08:00 |
| `broker_issue_daily` | `_task_broker_issue_daily` | 23:45 | `(broker_id, account, issue_date)` | | | GAP-50 (old D11) |
| `trade_fills` | `trade_fill_poll` (prod only, 20 s, 7 post-close tail sweeps) | | | | | The trade book is today-only, so a long outage loses fills until the Console reconcile |

---

## Part D - When the server is down or restarts

*In plain words: what is lost, recovered or overwritten when the API or conn-service restarts at each time of day.*

### D.1 Restart impact and idempotency, by time of day (old section 10)

Review scope note: the original reviewer did **not** fully read `ticker_watchdog.py`, `warm_tasks.py`, `order_poll`, `trade_fill_poll`
internals, `entry_baseline_reconcile`, `dhan_pnl_sync` idempotency and `perf_snapshot` internals; those rows are UNCLEAR.

Facts that apply to every row:
- Dev and prod use **separate databases** (`backend/api/database.py:37`), so every `task_markers.*` key is per environment.
- Dev and prod **share the broker credentials and the conn-service UDS**. A dev push never restarts `ramboq_conn`. A prod
  deploy restarts it only if `backend/brokers/`, `backend/shared/` or the conn unit changed (`webhook/deploy.sh` ~L283-290),
  and it first deletes `kite_tokens.json` (`webhook/deploy.sh:374`), which forces a fresh Kite login.
- Prod-only jobs: content generation (`market_content.py:353`), P&L sync (`pnl_sync.py:651`), expiry and live orders.
  `is_engine_idle` gates most dev jobs.
- "Fire-state" key: **MEM** = lost on restart; **DB** = persistent marker.

#### 05:00-08:00
| Event | Fire-state | Restart behaviour | Verdict |
|---|---|---|---|
| 05:30 holiday refresh (`data_refresh.py:195-543`) | DB `task_markers.holiday_refresh_date`, written only at the END of `_hr_run_once` (L503) | A restart during the 05:30-08:00 retry loop re-runs everything via catch-up (L516). Holiday/special-session upserts and the DST sync are idempotent. If `_do_all` gives up after 08:00 it still marks done (L415, L503), so no retry that day | SAFE (see GAP-36 (old D19)) |
| Daily content cycle (`market_content.py:780-833`) | DB (report/outlook `generated_at` date, quota-block marker, give-up marker) | Spawned from the 05:30 wake-up (`data_refresh.py:433`) and `_task_market` (L323), only inside 05:30-08:00 (L349). Re-spawn is idempotent via DB needs-refresh checks. A restart mid-Gemini call can pay twice. Dev never generates | RISK: restart after 08:00 loses the digest and give-up alert (GAP-35 (old D4)) |
| 05:35 market-status report (`sc.py:1816-1890`) | DB `market_status_report_date` + MEM | Window [05:35, ~09:00) (L1865). The marker is written **before** the send (L1883), so it is at-most-once. No catch-up after the window | RISK (GAP-33 (old D2)) |
| P&L sync (`pnl_sync.py:534-674`, `pnl_sync_guard.py`) | DB `pnl_sync_cycle_done_date` (written by `_pnl_sync_finish`); the in-flight handle `_PNL_SYNC_TASK` is MEM | Spawned from `_hr_run_once` (L440). Waits for the `_pcf` marker == today, releases at 12:00 with CRITICAL, skips at >= 22:00. Resume needs a cycle marker, hr_marker == today and time < 22:00 (L450). Kite retries up to 5x at 30 min. A restart mid-Kite means another Playwright login | RISK/UNCLEAR: a first-ever run has no marker so never resumes (L456); `derive-pnl --write` idempotency not verified |
| 08:00 prev-close fix (`_ds_tick_prev_close_fix` `sc.py:934-973`, `_sg_recover_close_reset` L483-503) | DB `prev_close_fix_date` shared by both call sites, plus MEM | Runs once on or after 08:00. Sets `ltp = prev_close = close_price` on today-dated rows (`daily_snapshot.py:634-646`). **The marker is set even when the settlement map is empty or the fix swallowed an exception (L725).** The EOD guard skips and marks done if ANY today-dated holdings/positions row exists (L468) | RISK (GAP-59 (old D6), GAP-59 (old D7)) |
| 08:00 draft sweep (`sc.py:1688-1735`) | MEM only | A restart re-sweeps, deleting only pre-cutoff drafts, so idempotent. Alert only if n > 0. Skipped on non-trading days | SAFE |
| 08:00 ticker, API side (`sc.py:1570`, L620) | MEM sentinel | In conn mode it only calls `check_and_heal()` (L309-318) | SAFE |
| 08:00 ticker, conn-service (`service/app.py:1144-1246`) | MEM `_last_restart_date`, window [open, open+5 min). The quiet window is stateless (`calendar_gate.py:257`) | A conn restart after 08:05 is covered by watchdog Phase 1 (L723-733). `_last_restart_date` is set before the attempt (L1225) | SAFE |
| Instruments/chain warm (`data_refresh.py:20-144`) | MEM TTL | Every API restart re-warms at +120 s and +10 s on **both dev and prod**. A restart before ~07:30 warms yesterday's dump | Resource RISK only (OOM history, L47) |
| Kite prewarm in conn (`app.py:840-957`) | window 06:00-06:14 | A deploy restart deletes `kite_tokens.json` and forces a fresh login | RISK (GAP-37 (old D12)) |

#### 08:00-15:30
| Event | Fire-state | Restart behaviour | Verdict |
|---|---|---|---|
| Lifecycle open/close/close_settled (`market_lifecycle.py:218-330`, hydrate 357-486) | MEM, hydrated from `market_lifecycle_events` over 26 h | A cold start seeds silently. A restart inside the +15 min window fires settled correctly. After the window it is treated as settled, never retroactive. Handlers (`market_lifecycle_handlers.py:49-190`) are idempotent upserts | RISK (GAP-01 (old D8)) |
| 09:15 `market-open-nse` | DB Agent status, `last_triggered_at`, cooldown 1320 (`agent_engine_specs.py:1263,1289`) | `fire_at` window is 360 s (`agent_engine_windows.py:95`). The perf loop waits the full interval BEFORE its first cycle (`perf_refresh.py:1634`). No double fire | RISK (GAP-34 (old D3)) |
| Pre-close alerts | DB agent cooldown + MEM `_V2_LATCH`, hydrated once per process from `agent_events` (`agent_engine.py:288-355`) | A DB hiccup at hydration means a cold latch | SAFE (GAP-38 (old D15)) |
| Expiry auto-close (`actions_live.py:2369`) | DB cooldown 15 min; per-leg in-flight check against the DB (`expiry.py:1430`) | HELD by default. No double order | SAFE |
| Hold auto-release (`order_tasks.py:136-200,593-672`) | DB `hold_json.auto_release_at` | Overdue rows are released on the first sweep after restart. `release_held_order` uses `with_for_update` + a status guard | RISK (GAP-15 (old D14)) |
| `_task_expiry_check` (`post_market.py:45`) | MEM | Log-only | SAFE |

#### 15:30-23:30
| Event | Fire-state | Restart behaviour | Verdict |
|---|---|---|---|
| 15:31 non-MCX unsub (`sc.py:976`, L506) | MEM | Re-fires on every restart after 15:31, including weekends. No-op in conn mode (L181) | SAFE |
| 15:45 close snapshot (probe `sc.py:64`, SessionGuard L522) | MEM `_snapshot_fired_today` seeded from `daily_book` (L778-887) | Match window +-1 min; NON-MCX catch-up has **no upper bound**. Upsert on `(date, account, kind, symbol)` (`daily_snapshot.py:276`). A per-account error returns False so the 30 s tick retries (L146-153) | SAFE (GAP-09 (old D10)) |
| Strategy snapshot (`post_market.py:993-1078`) | MEM `state["strategy_done"]` only | Re-fires on any restart after 15:45, rewriting from **LIVE MTM** | RISK (GAP-13 (old D5)) |
| Visitor report (`ops_tasks.py:130-218`) | none | A restart runs with Telegram suppressed (L210) | RISK (GAP-51 (old D9)) |

#### 23:30-00:15
| Event | Fire-state | Restart behaviour | Verdict |
|---|---|---|---|
| MCX ticker stop (`sc.py:1041`, L537) | MEM | The post-midnight [00:00, 02:00) rule counts as the previous day. Skipped on Sat/Sun 00:xx because gate rows are [] (L1050-1053). Conn mode is a no-op that marks idle | SAFE in conn mode (GAP-52 (old D16)) |
| Conn nightly disconnect (`app.py:1214`, L985) | stateless | | SAFE |
| MCX close snapshot | Sentinel seeded with `ltp > 0 AND captured_at >= close boundary` (L850-880) | SessionGuard window [anchor, next-day 02:00) (L596-607). **Three writers hit the same upsert key** | GAP-09 (old D10) |
| NAV (`post_market.py:746-916`) | DB `nav_compute_done_date` + MEM | Winter 23:55+15 wraps, so clamped to 23:59 with a near-zero force grace. A restart after midnight loses the day. `nav_daily` is dated by calendar date (`nav.py:1412`). Force never downgrades an existing row | RISK (GAP-07 (old D1)) |
| Close summary (`post_market.py:529-690`, `api/helpers/post_market_markers.py`) | DB `close_summary_done_date`, written **after** a successful send | Window [23:45, 00:00); winter [23:59, 00:00). No catch-up. A partial send-then-raise retries and **doubles** the send | RISK (GAP-19 (old D1)) |
| Expiry-devolve backfill (`sc.py:1108-1185`) | DB marker + MEM, marked BEFORE the run | Failures are not retried | RISK (low) |
| Broker issue daily (`ops_tasks.py:221-282`) | none | Startup aggregates only yesterday; the 23:45 run covers only that day | RISK (GAP-50 (old D11)) |
| Monthly statement (`post_market.py:1081-1147`) | MEM `monthly_done`; per-LP DB `MonthlyStatement` dedup | Runs daily after 02:00. Double-send between send and row write is UNCLEAR | UNCLEAR |

#### 00:15-05:30
| Event | Fire-state | Behaviour | Verdict |
|---|---|---|---|
| 02:30 `app_messages` prune (`post_market.py:1150`) | MEM, window [02:30, 04:00) | A restart outside the window skips the day | SAFE |
| 03:00-03:35 purges and sim cleanup (`ops_tasks.py`, `retention.py:140-348`) | each runs at startup +30..+300 s then daily | Time-cutoff DELETEs | SAFE |
| 04:00 perf snapshot | | | UNCLEAR |
| Closed-hours refresh (`lifecycle.py:49-109`) | | Cache bust only | SAFE |

#### Boundaries
- **Midnight:** the MCX stop and backfill ticks treat `now < 02:00` as the previous session (`sc.py:1056`, L1160). The latch resets at the first live cycle after the date flips (`agent_engine.py:140-145`). NAV and close-summary windows end at midnight with no catch-up. `daily_book` uses `session_date_of`; NAV, sparkline, visitor and broker-issue use the calendar date.
- **08:00:** pcf, draft sweep, instruments, conn ticker, content give-up and the P&L gate all coincide. SessionGuard runs CloseReset before the startup snapshot, which is the correct order. `_startup_spawn_window_open` is false from 08:00, so there is no content catch-up.
- **Weekend/holiday:** the NAV target falls back to 16:00. The strategy snapshot fires on any day after 15:45. `fix_daily_book_prev_close` returns early on non-trading days, yet the pcf marker is still set (`sc.py:970-973`). The ticker is not connected by design when the calendar says closed. `_ds_startup_snapshot` skips when the session date is not a trading day (L906).

### D.2 Impact of server inactivity, by outage window (old section 11)

*This table answers: for each outage window, what is lost and what the operator sees.*

"API down" = `ramboq_api` stopped (crash, deploy, host). "Conn down" = `ramboq_conn` stopped.

| Outage window | Lost | Recovered on restart | Stays wrong until | What the operator sees |
|---|---|---|---|---|
| API down 00:00-05:30 | Nothing time-critical | SessionGuard + sentinel preload; the 05:30 catch-up runs if up after 05:30 | | |
| API down 05:30-08:00 | 05:30 refresh, content cycle, P&L spawn, 05:35 report | Holiday catch-up and pcf run on restart. The report is **not** recovered. Content is stale if the outage passes 08:00 | Next day (report); next generation (content) | Stale Market page, no 05:35 message |
| API down 08:00-09:00 | The 08:00 tick (pcf, sweep, ticker) | Catch-up on restart | `prev_close`/`ltp` hold yesterday's values until the fix runs | |
| API down in market hours | Performance and agent cycles, `market-open-nse` if it spans the 360 s window, order poll | Lifecycle hydration, `recover_live_chases`; the first cycle comes **5 min after restart**. The intraday equity MEM deque is lost (`perf_refresh.py:47`). A close is replayed if the restart finds an `open` audit row with no `close` (GAP-01 (old D8)) | Intraday charts | Gaps in intraday charts |
| API down 15:30-15:45 | `nse:close`, interim NAV, movers | Lifecycle open_pending or the 15:45 SessionGuard | EOD row gets a later `captured_at` | |
| API down 15:45-23:30 | Probes and the strategy snapshot | NON-MCX recovered by SessionGuard with no upper bound. Strategy snapshot re-fires with **live** values | Strategy snapshot values | |
| API down across the MCX close window (23:30/23:55-00:15) | MCX EOD, `mcx:close`/`close_settled`, NAV, close summary, devolve backfill, visitor report | SessionGuard McxSnapshot recovers while now < next-day 02:00 (`sc.py:605`). **NAV and close summary are NOT recovered** | Permanently for that day | No close summary; a NAV gap or interim value |
| API down 00:15-02:00 | Same as above | Catch-up window ends at 02:00; then the 08:00 job repairs prev_close only | | |
| API down 02:00-05:30 | Purges, monthly statement, `app_messages` prune (window ends 04:00) | Startup runs of the purges catch up | | |
| Full-day outage | | Only date-keyed markers help (holiday, pcf, content, P&L resume) | NAV and close summary for that day are unrecoverable | |
| Weekend outage | Little | Monday catch-up runs. A Sunday-session restart does not write a live-fetch snapshot (`sc.py:906`) | | |
| Outage spanning a holiday | A same-day special-session row or MCX evening-closed row is missed until the next 05:30 run | `_TODAY_NSE_OPEN` is cached at startup and 05:30 only (`exchange_clock.py:188-205`), so a long-running process can be stale (UNCLEAR) | | |
| Conn-service down only | Live ticks stop (mmap buffer), broker REST and orders fail, Kite re-login with cool-off | API schedulers keep running | LTPs freeze while broker-side Chg% may move | Ticker idle badge, amber account chips. Cool-off restored from `/tmp` but the failure streak is not (GAP-37 (old D12)) |
| Both down | Everything above | | | A prod deploy touching `backend/shared/` in market hours forces re-logins and a ticker restart |

### D.3 Money-accuracy re-ranking and per-write matrix (old section 14b)

*This table answers: for each write, what a second run, a skipped run and a late run do to money figures.*

"2x" = what a second run does. "Skip" = what is wrong if the window is missed. "Late" = a later run overwriting better data.

| Write | 2x | Skip | Late-overwrite |
|---|---|---|---|
| `daily_book` close snapshot (`daily_snapshot.py:797`) | Same key `(date, account, kind, symbol)`. Upsert (L276-293): `ltp = COALESCE(NULLIF(new,0), old)` (a later non-zero replaces the earlier; protected only for qty=0 rows); `total_pnl` always replaced; `day_pnl`/`payload_json` replaced when new `ltp` is not NULL, so a non-settled write **clears the `settled` flag**; `captured_at` always replaced; `prev_close` never overwritten. Routine overlaps: 15:45 probe + `nse:close_settled`; 23:45 probe + `mcx:close_settled`; `cds:close` snapshots every account while MCX is open | Closed-hours positions, holdings, Day P&L show the previous session until the next session's first snapshot. SessionGuard recovers NON-MCX with no upper bound, MCX until next-day 02:00 (`sc.py:596-607`) | **Retroactive lifecycle `close`** (GAP-01): a restart within the 26 h lookback finds `open` with no `close`, marks `open_pending`, and fires `close` even at 07:00 next day; no lost audit row is needed, a lost one (fire-and-forget, `market_lifecycle.py:324-327,473`) is one more way in. The replay uses `market_open=True`, so the orphan prune also runs (GAP-72): live-broker snapshot overwrites the settled `ltp`/`total_pnl`/flag, moves `captured_at`, calls `write_nav_snapshot()` with no `target_date` (a `nav_daily` row dated TODAY at 07:00) and re-runs movers |
| 08:00 prev-close fix (`daily_snapshot.py:561`) | Guarded by DB marker + EOD guard (`sc.py:371-480`); an unguarded second run would set `ltp = prev_close = close_price` and wipe the day's `ltp` | **Marker is set anyway** on: empty/failed settlement map (L970-973, `_build_settlement_map` swallows errors L361-366), SQL failure (L725), EOD guard seeing any today-dated row (L468). No retry. Because the fix is inert (GAP-02) the practical effect is a misleading marker, not a wrong Day P&L today | Guarded by the EOD check; its MEM sentinel is asymmetric (below) |
| NAV (`post_market.py:746`, `nav.py:1332`) | DB `nav_compute_done_date` written after success (L884); overlapping writers (the `nse:close` interim, the retroactive replay, manual `POST /compute`) ignore it and upsert by `as_of_date`. Only an understated **forced** write is blocked from downgrading (`nav.py:1459-1474`) | Winter 23:55+15 clamps to 23:59 with ~1 min force window (L828); a restart after midnight loses the day; the `nse:close` interim row stands in; if that failed too the previous day's row or a carry-forward serves (`nav.py:1418`) | Wrong day: the replay writes today's calendar date at 07:00 |
| Strategy snapshot (`post_market.py:993-1078`) | MEM only; re-fires on every restart after 15:45; recomputed LIVE (`compute_unrealised_marked_to_ltp`) | | A 23:00 or Saturday restart replaces the 15:45 numbers with later/weekend marks; row date `timestamp_indian().date()` |
| Sparkline snapshot (`daily_snapshot.py:1358-1463`) | Same key as daily_book; replaced by `close_settled` | | Dated `now_ist.date()` (L1380): winter MCX settled write at ~00:10 lands on D+1 |
| Movers (`watchlist.py:265`) | Upsert | | The replay re-fetches live quotes and overwrites close-time movers |
| Close summary (`post_market.py:529`) | Marker written only after a successful send: a partial failure (Telegram sent, then raise) retries on the 30 s tick and **double-sends** | Window 15 min, 1 min in winter (`api/helpers/post_market_markers.py:close_window`); no catch-up | Figures fetched live after close via `_override_stale_close_from_snapshot`; accurate if the broker is reachable |
| 05:35 report | Impossible (marker precedes send) | Lost on any failure/restart | No money figures |
| Agent alerts | `market-open-nse`/pre-close: DB cooldown + hydrated `_V2_LATCH`; 2x only with a cold latch (`agent_engine.py:354`) and an elapsed cooldown | `fire_at_time` can be skipped (360 s window, first cycle delayed, `perf_refresh.py:1634`) | |
| Orders | Expiry auto-close 2x blocked by DB check `_exp_leg_in_flight_this_session` (`expiry.py:1430`); not blocked for a leg whose earlier order ended CANCELLED/REJECTED and is still open (re-chase by design). HELD auto-release: overdue rows release on the first sweep after restart (`order_tasks.py:136-200`); release has no market gate (`order_release.py:650-730`) and a stuck-OPEN sweep exists (`order_tasks.py:428-470`) | | An order placed hours after the intended deadline |
| P&L sync | Marker `pnl_sync_cycle_done_date`; a re-run repeats Playwright logins and relies on script upserts | Data stays behind; CRITICAL after 3 weekdays (`pnl_sync.py:437-494`) | The 12:00 fallback releases even if pcf failed, so Day P&L and realised P&L can overlap |
| Trade fills | | A long outage loses fills (trade book is today-only) | Console reconcile repairs |

**Sentinel asymmetry** (`sc.py:868-880`): the MCX sentinel needs `ltp > 0 AND captured_at >= close boundary`; the NON-MCX sentinel (`has_non_mcx`) is ANY holdings row, or any non-MCX positions row, in the 08:00-to-08:00 window. An 08:00-09:00 startup snapshot or forced refresh followed by an API restart seeds NON-MCX as "fired", so the 15:45 probe and SessionGuard/startup paths skip it (`sc.py:88`); only lifecycle writes remain.

#### Ranking by money accuracy, then double-send/order risk
1. Retroactive lifecycle `close` after a restart across a close (no lost audit row needed) overwrites settled values and writes a wrong-day NAV. Reproduce: kill the process seconds after the NSE close, restart at 07:00 next morning, compare `daily_book.captured_at` and `nav_daily`.
2. 08:00 prev-close failure paths mark done; because the fix is inert (GAP-02) the practical effect is a misleading marker, and the money risk is GAP-05 and GAP-18.
3. NAV day lost or misdated (winter 1-minute window). Reproduce: restart at 23:58.
4. Late HELD hold release after an outage (no market gate at release, GAP-15).
5. NON-MCX sentinel over-seeding.
6. Strategy snapshot overwritten by later or weekend live values.
7. Close summary missed or double-sent.
8. Overlapping close-event writers (`captured_at`, `settled` flag, `total_pnl`).
9. Sparkline calendar-date misattribution.
10. Non-money: `market-open-nse` miss, 05:35 report, weekly visitor Telegram, content give-up.
11. Cold `_V2_LATCH`; 12. broker-issue day basis; 13. conn deploy deletes tokens (streak not persisted), which can leave stale data feeding the cases above.
Settled: `market_open=True` nulls `ltp` per row for exchanges that are mid-session under the schedule calendar (`daily_snapshot.py:147,228`). Still unclear: chase placement window on restart.

---

## Part E - Writes and manual actions

*In plain words: which database writes are safe to repeat, and what operator edits and buttons really do at each time of day.*

### E.1 Database write-path idempotency (old section 15)

*Its candidate defects (P1-P12) are kept in F.5.*

Code-verified only (no DB, server or log access). Paths under `backend/`. "UNCLEAR" = the code does not prove it.

#### Cross-cutting facts
- **Unique constraints exist only in model metadata.** The schema is built by `Base.metadata.create_all` (`api/database.py:475-491,908`). Only a few indexes are created explicitly (`fo_entry_baselines.reconcile_key`, `exchange_schedule`, `broker_issue_daily`, ohlcv/intraday/holidays). `uq_daily_book_day_acct_kind_sym` (`models_ops.py:375`), `uq_trade_fills_*`, `nav_daily.as_of_date`, `uq_strategy_snap_pair`, `uq_movers_snapshots_date`, `uq_order_book_snapshots_kind_date` have no ALTER/CREATE UNIQUE INDEX anywhere. If a prod table pre-dates its constraint, every `ON CONFLICT (...)` below would **raise instead of dedupe**. UNCLEAR for prod; check with `\d daily_book` and the other tables.
- **Single process, no overlap expected.** Deploy is a plain `systemctl restart` (`webhook/deploy.sh:419`); `settings.py:1219-1225`: one API worker, no leader election. Dev and prod use separate databases (`backend/api/database.py:37`).
- **Marker reads use a per-process cache.** `task_markers.*` are rows in `settings`, written by select-then-add (`settings.py:1063-1084`); a second process or subprocess reads stale values.
- **Date attribution is inconsistent.** `snapshot_daily_book` and the devolve backfill use `session_date_of` (08:00 boundary). These use the calendar IST date: sparkline (`daily_snapshot.py:~1305`), `write_nav_snapshot` default (`nav.py:1412`), `_save_movers_snapshot` (`watchlist.py:281`), `_save_order_book_snapshot_async` (`orders_helpers.py:670`), strategy snapshot (`post_market.py:~1015`), and the `_snapshot_fired_today` sentinel dates (`sc.py:84`) while `_preload_snapshot_sentinels` uses `session_date_of` (`sc.py:~800`).

#### Per-table matrix
| Table / writer | Statement and dedup key | DB constraint | Second run | Concurrency / guards | Verdict |
|---|---|---|---|---|---|
| `daily_book` close and settled (`daily_snapshot.py:797`, `_UPSERT_SQL` 265-293) | UPSERT on `(date, account, kind, symbol)`, session-date default (L834) | `models_ops.py:375` (create_all only) | Overwrites most columns; `ltp` unless new is NULL/0; `prev_close` never; last writer wins on `ltp` and `settled` (note E.1-1) | Several interleaving writers, no row lock; the guards are listed in the note (note E.1-2) | RISK (GAP-64 (old P1), GAP-04 (old P2), GAP-61 (old P4), GAP-09 (old P5), GAP-63 (old P6)) |
| `daily_book` startup snapshot (`_ds_startup_snapshot`, `sc.py:~890`) | Same upsert | same | Overwrites an existing EOD row unless BOTH NON-MCX and MCX sentinels are set; with one missing, a full all-account fetch rewrites the already-final side too | Skipped on a non-trading day or while any market is open; prune off | RISK (medium) |
| Expiry-devolve backfill (`daily_snapshot.py:1233-1320`) | Same upsert with `captured_at` override (`:1194`) | same | Writes only symbols absent from the latest valid batch, so a second run is a no-op | Skips if no valid batch | SAFE |
| `fix_daily_book_prev_close` (`daily_snapshot.py:561-728`) | UPDATE `date = today` holdings/positions: with a map `prev_close = ltp = close_price`; else epsilon 999999 -> prior-day `ltp`; fills NULL `day_pnl` | n/a | Re-running the new-session branch stomps today's `ltp` back to the reference price (the corruption documented at `sc.py:354-376,452-468`) | Called from `_sg_recover_close_reset` (`sc.py:502`) and `_ds_tick_prev_close_fix` (`:971`). DB marker + `_pcf_eod_already_fired_today` (any `date = today` row, `sc.py:454-480`) | Inert, code-proven (GAP-02 (old P3)) |
| Orphan prune (`_delete_orphan_positions` L370, `_delete_prior_orphan_positions` L465) | DELETE `daily_book` positions rows whose symbol is not in the broker's current set (expiry-freeze exception) | n/a | Nothing further; **data loss is irreversible** | Runs only when `raw["positions"] is not None` and `market_open=True` (L768-783) | RISK (GAP-04 (old P2)) |
| Funds backfill (`routes/history.py:614`) | UPSERT `kind='funds'`, `symbol='__seg__'` | daily_book unique | Overwrites with ledger values | Admin-triggered | SAFE |
| Sparkline (`daily_snapshot.py:~1290-1380`) | Same upsert, account `__firm__`, `kind='sparkline'` | daily_book unique | Overwrites `payload_json` incl. `settled` flag, last writer wins; `ltp` frozen at first write (`qty=0`) | Date is the calendar date | RISK (low) |
| Migration backfill (`database_migrations.py:751`, run each startup `database.py:587`) | UPDATE NULL `prev_close` from prior date's `ltp` | n/a | Idempotent; also fills today's NULL rows after any restart | Uses prior-day `ltp`, possibly pre-settlement | RISK (low) |
| `nav_daily` (`nav.py:1332-1494`, `nav_phases.py:693-765`) | UPSERT on `as_of_date` (`nav.py:1458-1475`); non-trading carry-forward is DO NOTHING | `unique=True` (`models.py:586`) | A clean write always overwrites; only forced understated writes are protected (note E.1-3) | Scheduled 23:45, `nse:close` interim and admin `POST /compute` all write it; only the first uses the marker (note E.1-4) | RISK (GAP-61, GAP-62 (old P4)) |
| `strategy_snapshots` (`post_market.py:~1000-1075`) | UPSERT `(strategy_id, as_of_date)` calendar date | `uq_strategy_snap_pair` (`models.py:645`) | Overwrites with current live values; latch is MEM only; if live LTP is cold, `unrealised` falls back to `_algo_pnl_fallback_by_id.get(..., 0.0)` and **replaces a good 15:45 value** | No trading-day gate; if the server is down 15:45-midnight the day is never written, no backfill | RISK (medium, GAP-13 (old P10)) |
| `movers_snapshots` (`watchlist.py:153-181`) | UPSERT `uq_movers_snapshots_date`, calendar date | `models_sys.py:461` | Overwrites with the latest | Route saves gated on `nse_is_open` (`:1210`); `_force_movers_snapshot` returns 0 without writing if quotes fail (`:310-312`) | SAFE |
| `order_book_snapshots` (`orders_helpers.py:668-690`) | UPSERT `(kind, date)` calendar date | `models_sys.py:498` | Overwrites | | SAFE |
| `intraday_bars` / `ohlcv_daily` (`persistence/db_worker.py:268-340`) | INSERT ... DO NOTHING on `(symbol, exchange, date[, interval, bar_ts])` | PRIMARY KEY (`persistence/migrations.py:28,110`) | First write wins permanently | `ohlcv_daily` persists only `date < today` (`ohlcv_store.py:335-338`). `intraday_bars` has no today/forming-bar filter (`intraday_store.py:210-223`) | `ohlcv_daily` SAFE; `intraday_bars` RISK (GAP-41 (old P9)) |
| `perf_snapshots` (`perf_snapshot.py:312-356`) | Plain INSERT, append-only | none, none intended | Adds rows; the one-time disk backfill runs only when the table is empty, so a crash after the first file leaves the rest uningested (`:359-398`) | | SAFE (low) |
| `trade_fills` (`trade_fills.py:219-229`, `trade_fill_poll.py`, `trade_fill_reconcile.py:100-250`, `trade_fill_derived.py`) | INSERT ... DO NOTHING on `(broker, account_key, trade_id)` from three writers: live poll, Console reconcile (`quality='backfilled'`), Groww derived (`trade_id = "<order_id>:<cum_qty>"`) | `uq_trade_fills_broker_acct_trade` (`models_trade_fills.py:60`) | No-op; the first writer's higher-quality row wins | Prod only, not idle; 7 tail sweeps after close; commodity fills with unknown lot size deferred; Groww prior cumulative qty read from DB so restart-safe | UNCLEAR / RISK (GAP-40 (old P8)) |
| `task_markers` (`settings` table, `settings.py:1036-1084`) | select-then-add / update on `Setting.key` | `settings.key` unique (`models_ops.py:261`) | Overwrites the value | Not atomic across processes; cache stale in another process | SAFE (1 process); RISK if a 2nd writer appears |
| `market_lifecycle_events` (`market_lifecycle.py:727-758`) | Plain INSERT, fire-and-forget, **after** the handlers ran | none (indexes only) | A crash/DB outage between dispatch and persist loses the row; hydration then sees `open` with no `close` -> `open_pending` -> `close` handlers fire again on the next poll | A hydrated window that elapsed without a recorded settled event is marked settled, never retroactive | RISK (GAP-01 (old P2)) |
| `market_holidays` (`broker_calendar.py:343-390`) | UPSERT PK `(exchange, date)` | PK | Refreshes `source`/`captured_at`; **never removes a revised date** (documented) | | SAFE (adds); RISK (low) for stale holidays |
| `market_special_sessions` (`broker_apis.py:2470-2590`) | UPSERT `WHERE source='nse_auto'` (operator rows protected) + reconcile DELETE limited to `nse_auto` | PK `(exchange, date, start_time)` | Idempotent; refuses to reconcile when the fresh closed-set is empty but auto-rows exist | | SAFE |
| `exchange_schedule` (`exchange_clock.py:~748`) | Seed INSERT ... DO NOTHING on `uq_exchange_schedule_gate_date_session`, one-time `weekdays` UPDATE | `database_migrations.py:899-909` (explicit, NULLS NOT DISTINCT) | No-op. Operator edits (`routes/exchange_schedule.py:154`, plain add): duplicate handling UNCLEAR | | SAFE (seed) |
| `news_headlines` (`routes/news.py:437-514,788`) | check-then-add on PK `link`, in-process `_NEWS_WRITE_LOCK` | PK | Existing links skipped | A 2nd process would hit IntegrityError and roll back its batch | SAFE |
| `market_report` / `market_outlook` (`market_content.py:99-130,515-540`) | `s.get(id=1)` then update/add | PK `id` | Overwrites the single live row | Digest publisher checks "today's row exists and is not a digest" (`:250-252`), also check-then-act | RISK (low) |
| `market_report_history` / `market_outlook_history` (`market_history.py:34-67`) | UPSERT on `cycle_date`; a non-primary row (digest) cannot replace a primary (`ai`/`claude`) | `unique=True` (`models_market_history.py:21`) | An `ai` regeneration replaces a `claude` row (both primary) | | SAFE |
| `visitor_log` (`backend/scripts/visitor_report.py:332-381`) | UPSERT `(ip, seen_date)` with `request_count = visitor_log.request_count + excluded.request_count` | `ix_visitor_log_ip_date` (`models_sys.py:180`) | **Second run double-counts**: `_run_once(send_telegram=False)` runs at every startup and again nightly (`ops_tasks.py:~195`), each parsing the whole day's log | | RISK (GAP-39 (old P7)) |
| `broker_issue_daily` (`ops_tasks.py:262-316`) | UPSERT `SET issue_count = EXCLUDED...`, recomputed from `broker_connection_events` | `uq_broker_issue_daily_broker_account_date` (`persistence/migrations.py:190`) | Same values if source events unchanged | Filter uses `event_ts::date` (DB timezone) vs an IST `target_date` (`:~276`); UNCLEAR if the DB is UTC | RISK (low) |
| `app_messages` / `log_events` (`app_message.py`, `log_store.py:258-268`) | Plain bulk INSERT; DELETE by retention / `retain_until` | none | Append-only, so a replay duplicates; whether event-agent evaluation dedups sends after a restart was not read | | UNCLEAR |
| `algo_orders` drafts sweep (`sc.py:1613-1700`) | SELECT ids (`mode='draft'`, `status='OPEN'`, `created_at < last 08:00`), DELETE by id | | Re-run deletes nothing new (fixed cutoff; MEM flag only) | Calendar trading-day gate | SAFE |
| `fo_entry_baselines` (`entry_baseline.py:202-215`, `entry_baseline_reconcile.py:552-600`) | INSERT ... DO NOTHING on `algo_order_id` or `reconcile_key` | `uq_fo_entry_baselines_algo_order_id` (`models_algo.py:401`), `...reconcile_key` (explicit, `database_migrations.py:191`) | No-op | Reconcile checks for an existing `(account, symbol, session_date)` row and defers on a query error | SAFE |
| `broker_pnl_history` (`pnl_history.py:157-262,~1130`; `kite_console_pnl_sync.py:~2010-2070`) | UPSERT `(account, report_type, dedup_key)` (tradebook `exchange:order:trade`; pnl `symbol:expiry:pull_start:pull_end`); ledger and Dhan derived rows are delete-then-insert in one transaction | `uq_broker_pnl_history_account_type_key` (`models_sys.py:953`) | Idempotent for tradebook and ledger; overlapping pnl pulls give several rows per symbol (reader picks the latest pull per month). The Kite ledger refuses to delete on an empty pull | Delete-then-insert for ledger and Dhan derived rows; an empty `own_groups` wipes the account (GAP-44) (note E.1-5) | SAFE (tradebook/ledger); RISK (Dhan derived) |
| Hold auto-release (`order_tasks.py:136-260`, loop 649-671) | Reads HELD rows (LIMIT 500) and calls `get_release_handler(category)(row.id, actor="auto-release")`; idempotency relies on the handler's own `with_for_update()` + `status != "HELD"` guard (not read) | | After downtime, rows past `auto_release_at` are released at the first scan after restart (30 s loop, no marker) | | UNCLEAR / RISK |

**Detail notes for the trimmed E.1 cells** (full original text):

- **E.1-1** (`daily_book` close and settled): Overwrites `qty`, `avg_cost`, `total_pnl`, `segment`, `exchange`, `captured_at` unconditionally; `ltp` unless new is NULL/0 or the old row has `qty=0`; `day_pnl`/`payload_json` only when new `ltp` is non-NULL; `prev_close` never touched; `prev_close_backup` COALESCE'd. **No settled comparison: last writer wins on `ltp` and on `settled`**
- **E.1-2** (`daily_book` close and settled): Interleaving writers: lifecycle close/settled, probe/recovery, startup snapshot, admin (`routes/admin.py:1239`), re-enable refresh (`brokers.py:534`); no row lock. Guards: mid-session rows get `ltp`/`day_pnl` NULL (`daily_snapshot_rows.py:174`); zero-payload guard (`:95`); prune gated on `market_open=True` (L781); sentinel preload; `trades` rows only when `target_date` = IST today
- **E.1-3** (`nav_daily` (): A clean write always overwrites; **no "never regress a good row" rule for clean writes**. Only forced understated writes are blocked when a row exists (`nav.py:1431-1448`); an unforced understated write skips (`:1423`)
- **E.1-4** (`nav_daily` (): Writers: scheduled 23:45 (`post_market.py:~760-900`, marker `NAV_KEY`), `nse:close` `_snapshot_nav` (`market_lifecycle_handlers.py:119`, no marker/target/force), admin `POST /compute` (`routes/nav.py:671`, none). `_task_nav_compute` is dead code
- **E.1-5** (`broker_pnl_history` (): `write_dhan_derived_pnl_rows` deletes all derived rows for the account then inserts; **if `own_groups` is empty (partial tradebook fetch) the account's derived rows are wiped**

Not verified: event-agent dedup of alert sends after a restart; duplicate handling in `routes/exchange_schedule.py:154`; whether prod tables carry the unique constraints; the `release_held_order` stale-price guard.

### E.2 Manual intervention around market hours (old section 16)

*Old 16.1 (two calendars) is now B.2.2; old 16.5 (M1-M14) is kept in F.6. Sub-sections below: E.2.1 (old 16.2) when an edit takes effect, E.2.2 (old 16.3) edit x time window, E.2.3 (old 16.4) manual triggers.*

Code-read only; nothing was run. `b/` = `backend/`. (U) = unclear or conditional.

#### E.2.1 When does a manual edit take effect?
| Edit | Cache / consumer | Refresh mechanism | Latency | Restart? |
|---|---|---|---|---|
| `exchange_schedule` POST/PUT/DELETE | exchange_clock `_CACHE` (`exchange_clock.py:79,219`) | CRUD only zeroes `_cache_loaded_at` (`exchange_schedule.py:105-108`). **No periodic reloader**; only `refresh()` callers are `settlement_cutoff_for` (positions/holdings/paper routes, draft sweep `sc.py:1638`), `load_today_open_time` (startup, 05:30), the DST force-refresh (`broker_calendar.py:250`) | Seconds if the positions/holdings UI polls; **unbounded on a quiet night (U)**; the module's "within one poll cycle" is unproven | No |
| same | `_TODAY_NSE_OPEN` (`exchange_clock.py:84,193`) | Startup and 05:30 only | Until next 05:30 or restart | Yes for same day |
| same | `_MARKET_STATUS_CACHE`, `is_segment_open_cached` (`market_status.py:243`) | Once per IST day, baked from `_get_segments`; never invalidated by the CRUD | Until next IST day | Yes for same day |
| same | conn_service `_mcx_gate_bounds_cache` (`calendar_gate.py:140,220`) | Per IST day | Next day | conn_service restart |
| same | `_nonmcx_unsub` / `_ticker_stop` sentinels (`sc.py:976,1041`); `_snapshot_fired_today` (`sc.py:21`) | Fire once per day | An edit after they fired is ignored | Restart (DB re-seed) |
| `market_special_sessions` (no CRUD route found; direct SQL) | `_SPECIAL_SESSION_CACHE` (`broker_apis.py:2564`), keyed by IST date | Warmed at startup and 05:30 (`data_refresh.py:458`) | **Invisible for the rest of that day** to order/chase/lifecycle/agents; conn_service sees it immediately (cross-process disagreement) | Yes |
| `market_holidays` (direct SQL) | `holidays_store._MEM_CACHE` (Tier 1, no TTL), `_HOLIDAY_CACHE` (Tier 2, date-keyed, `broker_apis.py:2402`) | `/health/invalidate holidays_snapshot` pops Tier 1 and deletes the `holidays_snapshot` table only (`runtime_state.py:241`); Tier 2 keeps serving the stale set | Rest of the day | Restart |
| same, after 05:30 | `_mirror_to_holidays_store` (`data_refresh.py:385`, `broker_calendar.py:306`) | Overwrites Tier 1 with the NSE-feed set only, **dropping operator-only holiday rows** | Until restart (the DB re-read brings the manual rows back) | n/a |
| `market.extra_trading_days` PATCH | settings `_CACHE`; `invalidate_cache` (`settings.py:1117`) | Async reload; read per call (`date_time_utils.py:89`) | Near-immediate in the API; conn_service reads the DB | No |
| `market_segments` YAML | config loaded once at import (`utils.py:46-54`) | None; the `is_any_segment_open` docstring claim of live YAML edits is false | | **Yes** (API and conn_service separately) |
| MCX DST close sync | default MCX row | 05:30 only, `source='system'` rows only (`broker_calendar.py:232`) | Next 05:30 | n/a |
| Frontend | `/api/market/status` cached 60 s server-side (`market.py:~427`); `marketHours.js` re-fetches after 2 min or a boundary crossing | | up to ~2 min | No |

#### E.2.2 Edit x time-window matrix (time-specific consequences only)
| Edit | Window | Consequence |
|---|---|---|
| Add a holiday row (`open_time=NULL`) for today (schedule calendar) | before 05:30 | Picked up if the cache refreshed before 05:30 |
| | 05:30-08:00 | The 08:00 prev_close job is skipped via `_is_market_day_today` |
| | 08:00-09:15 | prev_close fix already ran (marker); **not re-triggered or reversed** |
| | mid-session | Gate flips to snapshot mode; live positions/holdings switch to the snapshot path; unsub will not fire because `close_t` is None (U) |
| | at/after close, before +15 | Snapshot probe sees `open_time None` and skips; an EOD due soon is **silently missed, no re-trigger** |
| | after snapshot | Nothing is undone |
| Add a special session / Muhurat (YAML + schedule calendars) | any time after 05:30 | `_SPECIAL_SESSION_CACHE` was warmed at 05:30, so the add is **invisible to order/lifecycle/agents** until restart |
| Change `close_time` earlier than now (schedule calendar) | mid-session | `_ds_tick_nonmcx_unsub` / `_ds_tick_mcx_stop` use a bare `now.time() >= close+1`, so they fire at the next 30 s tick, **unsubscribing tickers mid-session** and latching the sentinel (`sc.py:976,1041`); `_run_nav_compute_once` has `if now.time() < target: return` (`post_market.py:819`), so NAV fires at once and `mark_done` latches; the devolve backfill also fires early (`sc.py:1108`) |
| Change `close_time` later after the unsub/stop sentinel fired | any | No re-subscribe (once per day per process); live ticks lost until restart (U: `_ds_tick_ticker_restart` may partly cover it) |
| Change `snapshot_time` later after the snapshot fired | after snapshot | `_snapshot_fired_today` blocks a second fire: **ignored**, no re-trigger |
| Move `snapshot_time` earlier than now, not yet fired | | The window is +-1 min (`exchange_clock.py:533`), so it is **missed** until a restart's SessionGuard catches up (`sc.py:522`) |
| Delete a date row / add a date row after the sentinel is set | | No undo; new `snapshot_time` ignored |

#### E.2.3 Manual triggers and entries
| Trigger | Guard | Writes | Idempotency | Effect by window |
|---|---|---|---|---|
| `POST /api/admin/pnl/snapshot` (`admin.py:1205`) | `admin_guard`; `market_open` auto-set by `is_any_segment_open` (YAML calendar, `admin.py:~1227`) or from the body. **No trading-day guard, no source tag.** `target = timestamp_indian().date()` (calendar, not session date) | `daily_book` upsert for all accounts; `captured_at = now()` (`daily_snapshot.py:265-296`). If `market_open` is True it prunes orphan position rows for `(target_date, account)` and prior orphans (`:771`, `_delete_orphan_positions` `:370`) | Converges, but no lock and each call bumps `captured_at` | Weekend/holiday: rows dated that day, newer than the last real EOD. Past date: stamps today's live data onto the past date, prunes if `market_open` is True. 00:00-08:00: a row for the new calendar date holding the prior session's data. Mid-session: `ltp` NULL for mid-session exchanges but `qty`/`total_pnl` change |
| `POST /api/nav/compute` (`nav.py:645`) | cap `trigger_nav_compute`; no market gate | `write_nav_snapshot` upsert on `as_of_date` (`nav.py:1332`); does **not** set `NAV_KEY` | Last write wins | Mid-session: interim value; after the scheduled EOD run: **overwrites** the EOD row (only an understated compute is skipped); after midnight: writes the new calendar date; weekend: carried forward if understated, else written |
| Re-enable connection (`brokers.py` PATCH -> `_force_refresh_one_account_after_reenable` L304) | Snapshot step (`_snapshot_books_if_closed` L457) only when closed per the schedule calendar, only if no row exists for the last completed session, `market_open=False` | Per-account `daily_book` rows | Skip-if-exists; safe on repeat | Between MCX close and +15 it writes early and the scheduled snapshot overwrites |
| `?fresh=1` on positions/holdings/funds | `fresh_live_call_allowed` (`snapshot_gate.py:623`) | Live fetch + cache invalidate | Fine | Pre-open of a trading day (e.g. 07:00 Tue): the documented residual gap where a live call can pair reset balances with frozen positions |
| `POST /api/admin/market/refresh` (`market.py:~493`) | admin, prod only, 10 min DB-persisted rate limit | Market digest content | Rate-limited | Not market-hours sensitive |
| `/api/admin/health/invalidate`, `/backfill` (`health.py:675,708`) | admin | OHLCV/holiday cache deletion | Idempotent | See E.2.1 for the holiday-cache gap |
| `POST /api/history/funds/backfill` (`history.py:1658`) | admin_guard | funds rows; the docstring contradicts itself (OVERWRITES vs ON CONFLICT DO NOTHING); Kite 501, Dhan not implemented (U) | | |
| Kite console / Dhan P&L sync CLIs (`scripts/kite_console_pnl_sync.py`, `dhan_pnl_sync.py`) | **No session-roll gate**: `wait_for_session_roll` / `session_roll_gate` (`pnl_sync_guard.py:31,92`) are wired only into the background wrapper (`pnl_sync.py:670`); the scripts contain no reference to them | tradebook/ledger realised P&L (feeds NAV) | Marker-driven incremental (marker semantics in the scripts, U) | Run before the 08:00 prev_close marker on a trading day: per the guard's own docstring, realised profit is counted twice (positions Day P&L and realised P&L, so NAV) |
| Expiry-devolve backfill, entry-baseline reconcile | **No HTTP endpoint**; only `_ds_tick_expiry_devolve_backfill` (`sc.py:1108`) / the pnl_sync cycle | `daily_book` rows | Marker + `_edb_mark_done` | `close_time` edits move its threshold (E.2.2) |
| Orders: ticket / basket (`orders_place.py:1381,1754`) | YAML calendar `_symbol_exchange_open` after a special-session prewarm; HALT via `get_bool_fresh`; prod-only live; circuit breaker | `AlgoOrder` | **No effective server-side dedup** for a double click (only the rejection circuit breaker): the only dedup key is a UUID the server mints per HTTP request (`orders_place.py:1507-1527`, `audit.py:234-240`) and the frontend sends none, so two clicks never match (GAP-23, GAP-75) | 08:00-09:15: closed (YAML calendar) though the schedule calendar says open; after close: 409; special session added after 05:30: 409 (cache); weekend/holiday: 409 |
| Draft create (`orders.py:2091`) | No market gate, no dedup | New OPEN row, `mode=draft` per POST | Not idempotent (two clicks = two rows) | Swept later (`_sweep_stale_drafts`, `sc.py:1613`) |
| Cancel / cancel-all (`orders.py:2410,2468`) | admin only; demo and dev refused | broker cancel | No market gate; not HALT-blocked (intended) | Any time |
| Held release (`orders_held.py:57`, `order_release.py:650`) | HALT first; `with_for_update` + `status == 'HELD'` gives double-click safety (second click 409) | `status='OPEN'`, clears `hold_json` (`order_release.py:729`), spawns `_chase_released` | Safe against double click and two operators | **No market-hours gate at release.** When closed, `chase_order` returns FAILED ("closed - chase not started", `chase.py:840`) without changing the row: the row stays OPEN with no broker order and the hold cleared (no longer listed as held). The stuck-OPEN sweep exists and re-verifies the position before re-chasing (`order_tasks.py:428-470`); the residual is a close order resumed at the next open, hours late (GAP-15) |
| Execution mode (`execution.py:1547`) | `designated`-only for live/halt | settings flags | Idempotent; `live` clears halt | Time-independent; lifting HALT triggers the TP retry |
| Simulator start (`simulator.py:194`) | `simulator.block_during_market_hours` default False | Sim state | Session lock | Not an accuracy risk |
| Agent save/activate with a past `fire_at_time` (`agents.py:390,534`, `agent_engine_windows.py:95`) | Format validated only | Agent row | n/a | Fires only within a 360 s window from `fire_at`; saved after the window: **silently never fires today**, no warning (U) |

Not verified (U): the real cadence of `settlement_cutoff_for` callers (sets the true latency of the `exchange_schedule` cache refresh); whether any operator runbook adds holidays to both the schedule calendar and the YAML calendar; whether the schedule UI polls or caches the table; whether the Kite/Dhan CLIs have other internal guards; GAP-65 (old M5) magnitude is settled as Low.

---

## Part F - Appendix: source findings (old IDs)

*In plain words: the original defect lists, unedited, so every old ID stays traceable. They are superseded by the register in Part A.*

### F.1 Source list (old IDs) - superseded by the register in Part A: old section 9, #1-15

*Superseded by the register in Part A; kept verbatim for traceability.*

Severity is a first guess for triage, not a verdict. Restart and idempotency findings follow in section D.1.

| # | Candidate | Why it matters | Evidence |
|---|---|---|---|
| 1 | Two open/closed systems disagree on weekday holidays (YAML calendar vs schedule calendar) | On a weekday NSE holiday with no operator date row the 08:00 prev-close fix, the 15:31 unsub, and the 15:45 snapshot still fire; they may write rows for a non-trading day | section B.2 item 1; `exchange_clock.py:638-663`; `daily_snapshot.py:590-595` |
| 2 | BCD and NCO have no `exchange_schedule` gate (fail-open) | The schedule calendar always treats BCD/NCO as open; NCO is also missing from the MCX gate | `exchange_clock.py:297-299,641,653` |
| 3 | Winter MCX close summary window is one minute wide (23:59-00:00) | A late 30 s poll skips the summary for the day | `api/helpers/post_market_markers.py:53-62`; `post_market.py:1188-1200` |
| 4 | NAV and strategy snapshot have no trading-day gate | May write rows on weekends/holidays | `post_market.py:711-743,993-1078` |
| 5 | Strategy snapshot fire-state is in-memory per process (no DB marker) | Restart after 15:45 re-fires; upsert makes it idempotent only if the write is an upsert (confirm in section D.1) | `post_market.py:993-1078` |
| 6 | Weekend 08:00 prev-close tick fires when no `exchange_schedule` row exists | Depends on `fix_daily_book_prev_close` returning 0; unconfirmed on weekday holidays | `sc.py:934-975,1662` |
| 7 | Stale "16:15 / 00:15 / 45-min" comments | Misleads reviewers; code uses close+1 and close+15 | section B.2 item 3 |
| 8 | `lifecycle :open` has no handlers; `market-open-nse` is a `fire_at_time` agent at 09:15 not tied to the open transition | If the market opens late (special session) the alert still fires at 09:15 | `market_lifecycle_handlers.py:192-206`; `agent_engine_specs.py:1285` |
| 9 | CDS: order gate is 09:00-17:00, lifecycle copies the equity 09:15-15:30 | `cds:close` snapshot fires 90 minutes before the CDS order window ends | section B.1 |
| 10 | `webhook/deploy.sh` has no market-hours deferral | A deploy restart can land mid-session or in a snapshot window (see section D.1) | `deploy.sh:31,233-290` |
| 11 | `claude-market` plist runs at 05:45 local time; the Mac may observe US DST | May fire at the wrong IST hour | plist:8-9 |
| 12 | Hygiene wall cap disagrees: `run.sh:6` says 6 h, `hygiene.yaml:5` says 9 h | Config drift | |
| 13 | A special session added after the first daily resolve is not seen until the next day or a restart | Same-day Muhurat edits silently ignored by cached loops | `bt/market_status.py:~255` |
| 14 | `ticker_watchdog` returns when the cutover switches off and `_supervised` restarts it with zero delay | Possible tight restart loop; shutdown path not traced. **Cross-check: not a gap**, the restarted task enters the direct-mode `while True` (`ticker_watchdog.py:367-389,426-430`) | section B.5 |
| 15 | TLM cron has two conflicting documented schedules | Operator confusion | `TLM_GUIDE.md:175-209`; `tools/tlm/README.md:173-190` |

### F.2 Source list (old IDs) - superseded by the register in Part A: old section 14, D1-D20

*Superseded by the register in Part A; kept verbatim for traceability.*

Accuracy and double-send impact first. "Reproduce" gives a restart minute.

| # | Defect | Evidence | Reproduce |
|---|---|---|---|
| D1 | **Close summary and NAV have no catch-up across the midnight/close window.** The close window caps at midnight (`api/helpers/post_market_markers.py`); in winter it is [23:59, 00:00) (`post_market.py:591`). NAV clamps to 23:59 with a near-zero force grace (`post_market.py:819,828`). A deploy overlapping 23:44-00:00 loses both. A NAV run after midnight is never written for that day. A partial send-then-raise retries and **doubles** the close summary (L688-689) | | Restart the API at 23:44:30 for 2 minutes; check `task_markers.close_summary_done_date` and `nav_daily` |
| D2 | **The 05:35 report is at-most-once**: the marker is written before the send (`sc.py:1881-1888`). A failure, pause or restart mid-send loses it | | Restart at 05:35:05 |
| D3 | **`market-open-nse` can miss its day.** Window 360 s (`agent_engine_windows.py:95`), the first cycle after restart waits the full interval (`perf_refresh.py:1634`), and a slow fetch can push it past 09:21. UNCLEAR whether it also fires on an NSE holiday when MCX is open at 09:15 (no holiday gate seen) | | Restart at 09:14:30 |
| D4 | **Daily-content give-up and digest are lost** if the process restarts after 08:00 (`market_content.py:349,829-833`) | | Stop the API 07:50-08:10 on a day Gemini failed |
| D5 | **The strategy snapshot is MEM-only and time-unbounded** (`post_market.py:1008-1014`). It re-fires on every restart after 15:45, including weekends, rewriting the row from **live MTM** | | Restart at 23:00 Saturday and compare `strategy_snapshots.unrealised_pnl` |
| D6 | **The pcf marker is set on failure or an empty map** (`sc.py:970-973`, `daily_snapshot.py:725`). A transient failure at 08:00 permanently skips the day's transition, leaving yesterday's values | | |
| D7 | **The pcf EOD guard can skip a legitimate run.** Any today-dated holdings/positions row triggers skip-and-mark (`sc.py:468`). A forced refresh before the job (e.g. `snapshot_daily_book(accounts=...)`) can cause it. UNCLEAR whether that route can write before 08:00 on the session date | | |
| D8 | **Lifecycle audit rows are fire-and-forget** (`market_lifecycle.py:324-327,727`). A cold boot after the open leaves no `open` row, so a later restart at 15:35 seeds cold and silently misses `nse:close` (L236-240, hydrate L473). Coverage then depends on the 15:45 probe and SessionGuard | | |
| D9 | **The weekly visitor Telegram is lost** on a restart around 23:35 Sunday (`ops_tasks.py:210,257`) | | |
| D10 | **Multiple writers hit the same key within minutes** (`market_lifecycle.py:297`, `sc.py:99-101`): NSE `close_settled` at 15:45 and the probe's NON-MCX snapshot fire in the same minute, and `cds:close` snapshots every account while MCX is open. They are idempotent, but `captured_at` is overwritten each time, which affects latest-batch selection. UNCLEAR whether a mid-session write nulls `ltp` | | |
| D11 | **Broker issue aggregation:** events after 23:45 are never aggregated unless a restart follows (`ops_tasks.py:242-282`). The `event_ts::date` day basis (UTC vs IST) is unclear | | |
| D12 | **A conn restart on deploy deletes `kite_tokens.json` and forces a re-login.** The cool-off failure streak is in memory (`connections.py:709`) and the file write is a non-atomic read-modify-write in `/tmp` (L738-748) | | Push a prod change under `backend/shared/` during 09:00-15:30 |
| D13 | **Day-attribution mismatches.** `snapshot_sparkline` uses `now_ist.date()` (`daily_snapshot.py:1380`) while `daily_book` uses `session_date_of`. NAV, the strategy snapshot and the broker-issue job also use the calendar date. In winter MCX `close_settled` fires at 00:10, so the sparkline row lands on D+1 | | |
| D14 | **Overdue HELD holds are released immediately on restart** (`order_tasks.py:136-200`). UNCLEAR whether the release handler refuses when the exchange is already closed | | Stage a hold, stop the API past its `auto_release_at` and the close, then restart |
| D15 | **Latch hydration runs once per process** (`agent_engine.py:288-355`); a DB hiccup starts cold and can re-alert standing breaches after the agent cooldown expires | | |
| D16 | The post-midnight MCX stop uses calendar-today gate rows (`sc.py:1050-1053`) and is skipped on Sat/Sun 00:xx. Harmless in conn mode; UNCLEAR in direct mode | | |
| D17 | Every API restart re-downloads instruments at +120 s on both dev and prod (`data_refresh.py:52`), and conn deploys re-login Kite | | |
| D18 | Intraday equity points are lost on restart (`perf_refresh.py:47`) and the first post-restart cycle is delayed by the full interval | | |
| D19 | The holiday refresh gives up after 08:00 yet still marks done (`data_refresh.py:415-418,503`), so there is no retry that day | | |
| D20 | UNCLEAR, not reviewed in detail: `ticker_watchdog`, `warm_tasks`, `order_poll`, `trade_fill_poll`, `entry_baseline_reconcile`, `dhan_pnl_sync` idempotency | | |

### F.3 Source list (old IDs) - superseded by the register in Part A: old section 12b D, G1-G15

*Superseded by the register in Part A; kept verbatim for traceability.*

| ID | Sev | Basis | Gap | Suggested fix / detector |
|---|---|---|---|---|
| G1 | HIGH | CODE | The 08:00 fix overwrites today's `ltp` and `prev_close` with Kite `close_price`, but `CLAUDE.md:488-490` says the canonical prev_close is `daily_book.ltp` from the settlement snapshot and NOT Kite `close_price`. Both statements are in the repo; which wins at runtime needs confirming. No per-symbol fallback: entries with close <= 0 are skipped, and the `daily_book` fallback runs only if the whole map is empty or raises | Alert on symbols in today's `daily_book` missing from the settlement map; compare map close to EOD `ltp`, flag deviation above a threshold |
| G2 | MED | CODE | The `_pcf_eod_already_fired_today` guard skips the 08:00 transition when any today-dated row exists; marker is shared across restarts; a skipped run is only a warning | Alert on the "SKIPPED" log line |
| G3 | MED | CODE | `prev_close` at 09:15 comes from `daily_book.ltp` (last snapshot LTP), which the code assumes equals the official closing price, but the snapshot is broker `last_price`, not the NSE closing price / DSP | Compare against an exchange BHAV/DSP file, or Kite `close_price` next morning; alert on drift above tolerance |
| G4 | HIGH | CODE + RULE | No closing/settlement price is ever fetched from the exchange. `close_settled` is just `ohlc.close`, which Kite documents as the previous close (mismatch, broker behaviour). Publish time on both exchanges UNCLEAR. The "+15 min, Kite publishes within ~10-15 min" comment (`market_lifecycle.py:50-56`) is an operator-approved assumption, not verified | Add an NSE BHAV / MCX settlement file fetch (T + ~30-60 min) and reconcile with `daily_book.ltp`; make `settled_offset_min` per exchange |
| G5 | MED | RULE | NSE pre-open (09:00-09:15) is not modelled: `last_price` pinned to `prev_close`, equilibrium/open price invisible, `ohlc.open` not consumed. Rows show zero move until 09:15 even if the real open gaps | Expose an indicative price when available, tagged apart from `pending_open` |
| G6 | MED | CODE | The pin covers CDS/BCD via the equity segment (opens 09:15) although currency trades 09:00-17:00 | Derive the pin from `currency_hours` for CDS/BCD |
| G7 | HIGH | CODE | CDS/BCD lifecycle uses the equity window: `cds:close` at 15:30, ticker unsub 15:31, but currency trades to 17:00. The NON-MCX gate lists `[NSE,BSE,NFO,BFO,CDS]`, BCD missing. The 15:45 EOD snapshot therefore stores CDS mid-session as EOD, and `close_settled` is wrong for currency | Separate CDS/BCD gate: close 17:00, snapshot 17:15 |
| G8 | LOW | RULE | The 15:40-16:00 post-close session is unmodelled; the 15:45 snapshot lands inside it. Likely benign if trades occur at the closing price. A closing auction on regular days is UNCLEAR (the Muhurat comment, `database.py:750`, mentions one for Diwali) | |
| G9 | LOW | CODE | Stale comments: `kite_ticker.py:745-748` ("16:15", "00:30"), `sc.py:169`, `lifecycle.py:67` | Refresh comments |
| G10 | MED | CODE | `_build_settlement_map` reads Kite `close_price` at 08:00 though the repo's own invariant says it lags to ~08:00. A 0 at the first tick is skipped per symbol and the once-per-day marker blocks any retry | Retry until the map is complete or a deadline passes |
| G11 | MED | CODE | The `close` (15:30) and `close_settled` (15:45) snapshots write the same fields from the same call; nothing checks the second is better than the first | Store both LTP and Kite `close_price`; flag when they differ beyond tolerance |
| G12 | MED | RULE | Expiry final settlement price (NSE underlying close; MCX expiry-day DSP) is not fetched; `expiry_freeze` only preserves the last snapshot; devolved contracts stay at last LTP | Reconcile expiry-day rows against the exchange settlement file |
| G13 | MED | UNCLEAR | MCX winter close 23:55 is DST-aware in lifecycle and snapshot-offset code, but the seeded `exchange_schedule` MCX row closes 23:30; if the DB row is not shifted, the 23:45 snapshot fires before the winter 23:55 close and stores mid-session prices as EOD | Daily assert: MCX snapshot_time >= actual close + offset |
| G14 | LOW | CODE | The MCX gate lists only `["MCX"]`; NCO missing | Assert every registry exchange resolves to a gate |
| G15 | LOW | CODE | MCX holiday evening: `close_settled` skipped if the exchange reopened in the window; check the evening session's own close still settles | |

### F.4 Source list (old IDs) - superseded by the register in Part A: old section 12c candidate defects, C1-C8

*Superseded by the register in Part A; kept verbatim for traceability.*

| ID | Defect | Reproduce | Detector / repair |
|---|---|---|---|
| C1 | **Silent empty snapshot reported as success (CF6)**: errors swallowed, sentinel set, nothing retries | Stop conn-service or break the broker at 15:45: `snapshot_daily_book` returns `errors=[]` and writes 0 rows | Return `errors` from `_fetch_account_data`; treat "0 rows for an account holding symbols" as failure and do not set the sentinel; alert if no batch for the session date by 16:15 NSE / 00:30 MCX |
| C2 | **Unbounded live prev_close fallback (CF1)** double-counts a day of move for loss guards, NavStrip, Pulse | Delete D's batch rows, load positions on D+1 in market hours | Cap lookback to the last trading session; flag "baseline stale" instead of using it silently |
| C3 | **NAV persisted at stale prices**: `nav_daily` for D written from the D-1 batch with no age check; feeds investor units | Skip D's close, let the 23:45 NAV job run | Check holdings batch age against the session date in `write_nav_snapshot`; refuse or tag the row; recompute D's NAV after the batch is fixed |
| C4 | **Frozen `prev_close` column**: stale broker `close_price` at first insert never corrected; positions closed-hours has no corruption guard | Insert a row during BHAV lag, or after Kite rolls `close_price` | `COUNT(*) WHERE kind IN ('positions','holdings') AND ABS(prev_close-ltp) < 0.005 AND qty != 0` on the latest batch, alert above a threshold; repair by SQL from the prior batch `ltp` |
| C5 | **Late startup snapshot (08:00-09:00) is dated the new session with `captured_at` > cutoff**: does not heal live prev_close but becomes the closed-hours "latest" | Restart at 08:30 on D+1 when D's close was missed | `_ds_startup_snapshot` should backfill with explicit D date and `captured_at` before the cutoff, or skip |
| C6 | **08:00 fix practically dead and its markers misleading**: marker written after failure, empty map or cold cache; stale comment at `daily_snapshot.py:625` | See CF5, 2b, 2c, 2f | Verify `updated=` in logs; if always 0, remove or repurpose; write the marker only on success |
| C7 | **Admin snapshot repair hazards** | `POST /admin/pnl/snapshot` with a past date after 08:00 | Add a session-date target and explicit `captured_at`, or document the SQL repair |
| C8 | **Detector gap**: no scheduled per-session batch-existence check, no prev_close ~ ltp ratio check | Section above | Add both, scheduled after each close |

### F.5 Source list (old IDs) - superseded by the register in Part A: old section 15 candidate defects, P1-P12

*Superseded by the register in Part A; kept verbatim for traceability.*

| ID | Defect | Reproduce |
|---|---|---|
| P1 | **MCX close/settled write can leave wrong `total_pnl` and baselines.** The upsert writes `total_pnl` unconditionally (`daily_snapshot.py:288`) while `ltp` and `day_pnl` are protected; `total_pnl` is built from live realised/unrealised even for mid-session rows (`daily_snapshot_rows.py:315-329,387`) and becomes tomorrow's `base_pnl`. A mid-session `nse:close` write at 15:30 (MCX still open) overwrites MCX rows' `total_pnl` with a 15:30 figure while `ltp` keeps the old value, so the row mixes two times; if the 23:45 MCX write never runs, that baseline persists | Stop the API 15:30-23:45, restart after midnight with sentinels seeded; compare `total_pnl` with the broker |
| P2 | **Stale-snapshot prune can delete real position rows.** Prune runs whenever `raw["positions"] is not None` and `market_open=True` (`daily_snapshot.py:768-783`), but `_fetch_account_data` coerces an ambiguous response (None, `{}`, no `net`) to `[]` (`daily_snapshot_fetch.py:221-222`); the empty list is then treated as a confirmed empty list and wipes today's rows for that account (only the marker is gated on `positions_confirmed`). Late hydrated `:close` events run with the default `market_open=True` (`market_lifecycle_handlers.py:71`). On a holiday a failed `fetch_holidays` defaults to "open on holidays" (`market_lifecycle.py:700-704`), so a spurious open/close can write a live batch | Crash at 22:00 with MCX open, restart at 07:50: `open_pending` fires `mcx:close` against a late fetch |
| P3 | **`fix_daily_book_prev_close` may never update anything.** Its skip condition is any `date = today` row (`sc.py:468-478`), the same set the UPDATE targets (`daily_snapshot.py:635,685`); rows written before 08:00 are dated to the prior session, so normally no calendar-today rows exist and the UPDATE touches nothing. Also `prev_close = daily_book.prev_close` has no COALESCE against EXCLUDED (`daily_snapshot.py:290`), contradicting the model comment (`models_ops.py:359-365`): a NULL first write is permanent unless the startup migration backfills it | Check logs for `[PREV-CLOSE-FIX] ... updated=` non-zero |
| P4 | **NAV: the interim row can become the permanent day record.** `nse:close` writes an unlabeled row excluding the MCX session; the 23:45 write overwrites it only if clean. If MCX is understated all evening every retry is skipped, including the forced one (a row now exists, `nav.py:1431-1448`), so the 15:30 figure stays. A clean admin `/compute` at any time (even mid-session) overwrites the final row; a re-fired `nse:close` after a restart does the same via `_snapshot_nav` (no marker check); a non-understated but LKG-substituted result also overwrites a fully clean row | |
| P5 | **`settled` flag and `ltp` are last-writer-wins.** Probe (`settled=False`) and lifecycle `:close_settled` (`True`) both fire around close + 15; a later `:close` for another exchange or the startup snapshot resets `snapshot_extras.settled` to false and overwrites `ltp` (named at `sc.py:788-791`) | |
| P6 | **Split batch stamps.** A later write that skips some rows (zero-payload guard) advances `captured_at` only for written rows; readers pick `MAX(captured_at)` per account (`snapshot_sql.py`), so skipped rows drop out of the latest batch and of the next day's baseline (`daily_snapshot.py:300-320`) | |
| P7 | **`visitor_log` double-count** on every restart and nightly run | Restart the API twice; compare `request_count` for one IP |
| P8 | **`trade_fills` duplicate or dropped fills (UNCLEAR).** Poll and Console reconcile dedup by `trade_id`; not proven that the live Kite `trade_id` equals Console's, nor that MCX quantity units match (the poll converts lots with `to_contracts`; `_console_fill` does not): a mismatch duplicates; a Console `trade_id` repeating across days is silently dropped (key has no date). Fills during an outage are recovered only from Console (T+1) with fuzzy origin attribution | Compare `present` vs `inserted` in `task_markers.trade_fill_reconcile_last` after a reconcile run |
| P9 | **`intraday_bars` freezes a forming bar.** Today's partial bars are persisted DO NOTHING and a non-empty DB hit counts as complete for today (`intraday_store.py:126-137,139-197`); past-session reads (e.g. `entry_baseline_reconcile.py:518-526`) can read a bar frozen mid-formation | |
| P10 | **`strategy_snapshots` overwritten with cold values** after a late restart | |
| P11 | **`daily_book` `trades` rows collapse** to one row per symbol per day (key has no trade id, `daily_snapshot_rows.py:392-416`); only the last fill's payload survives, and `_exchange_order_map` reads these | |
| P12 | **Date mismatches** across the tables in the cross-cutting facts, and `broker_issue_daily` UTC vs IST | |

### F.6 Source list (old IDs) - superseded by the register in Part A: old 16.5, M1-M14

*Superseded by the register in Part A; kept verbatim for traceability.*

| ID | Defect | Reproduce |
|---|---|---|
| M1 | **Admin snapshot has no trading-day or past-date guard, and its auto `market_open` can trigger pruning** (`admin.py:1206-1260`, `daily_snapshot.py:265,771,370`). Rows are written under a non-trading or past date with newer `captured_at`; the code's own docstring (`brokers.py:~410`) says such rows collapse Day P&L to zero. With `market_open` true, `_delete_orphan_positions` deletes that date's rows not in the live set | Dev: `{"date":"<past>","market_open":true}` after taking a position, diff `daily_book` for that date; or call on a Saturday and check the Day P&L baseline |
| M2 | **Holiday calendar split (YAML vs schedule calendar).** No holiday auto-writer for `exchange_schedule`: on an NSE weekday holiday present only in `market_holidays`, the prev_close job, live positions/holdings path, ticker unsub/stop and the 15:45 EOD snapshot all run as if open, producing a holiday-dated `daily_book` batch with newer `captured_at`; `_nav_target_is_trading_day` returns True | Dev: set a holiday only in `market_holidays`, check `is_exchange_open("NSE")` at 10:00 (an operator runbook may add both, U) |
| M3 | **Manual `market_holidays` rows lost after each 05:30 refresh** (`data_refresh.py:385`, `broker_calendar.py:306`, `broker_apis.py:2865`); `/health/invalidate` does not clear Tier 2; a restart restores them. The same holiday is honoured or ignored depending on uptime, and conn_service (DB direct) disagrees with the API | Insert a manual holiday, wait for 05:30, call `fetch_holidays` |
| M4 | **Close-time or snapshot-time edits fire once-per-day jobs at the wrong time** (`post_market.py:813-819`, `sc.py:976,1041,1108`, `exchange_clock.py:533`). Editing today's `close_time` to before now makes NAV (`target = close + 15`) fire immediately and `mark_done(NAV_KEY)` latch, so the real EOD NAV never runs and `nav_daily` holds a mid-session value until a manual `/nav/compute`; ticker stop and non-MCX unsub also fire at once | Dev: edit today's `close_time` to 5 minutes ago and watch the 30 s loop |
| M5 | **`_pcf_eod_already_fired_today` vs the winter MCX 00:10 snapshot (conditional)** (`sc.py:84-101,415`): the probe stamps `_snapshot_fired_today["MCX"]` with the calendar date D+1 at 00:10; at 08:00 D+1 the prev-close tick sees the sentinel equal to today and **skips the transition**; after a restart `_preload_snapshot_sentinels` seeds the session date D and behaves differently. This is the live winter regime (close 23:55). Magnitude (U) | Production log line "prev_close new-session transition SKIPPED" |
| M6 | **Sentinel seeding from non-close writes (conditional)** (`_preload_snapshot_sentinels`, `sc.py:778`): `has_non_mcx` is satisfied by any holdings row in the session window with no close-time filter (the MCX condition was fixed to require `captured_at >= close`). A mid-session manual snapshot or lifecycle write plus a restart (deploy) seeds the NON-MCX sentinel and the 15:45 probe EOD is deduped; lifecycle `:close`/`:close_settled` still writes EOD, so the loss is partial (magnitude U) | |
| M7 | **`_resolve_segment_status_today` receives gate dicts** (`market_status.py:16-38,180`): `holiday_exchange` is `sess.gate` ("NON-MCX"/"MCX"), not NSE/MCX, so `fetch_holidays("NON-MCX")` hits the NSE API and caches under the wrong key, and `fetch_special_sessions_async("NON-MCX")` is always empty. An NSE Muhurat entered under `exchange='NSE'` is invisible to closed-hours skip loops (order poll, trailing stop), and open/close times come from the schedule calendar baked once per day. Order-status polling may stop at the stale close on an extended-session day (runtime unconfirmed) | |
| M8 | **`PUT`/`DELETE /api/admin/exchange-schedule/{id}` return 500** (`exchange_schedule.py:169,211,245`; reproduced for the same pattern, cross-check 2026-12-23): both do `session.get()` (autobegin) then `async with session.begin()`, which raises "A transaction is already begun" on SQLAlchemy 2.0.48. The handler tests are tautological and never call the handlers (`tests/test_exchange_schedule.py:470-520`; `test_exchange_schedule_route.py` is `pytest.skip`). If it does work, secondary defects apply: PUT replaces fully and defaults `source="operator"` (`:75`), permanently excluding a system row from the MCX DST sync (`broker_calendar.py:232`) and from startup migrations (`exchange_clock.py:703-743`); omitting `weekdays` on a default row makes it apply every day (weekend open); setting `date` on a default row turns it into a one-day override leaving no default; POST has no past-date or `close > open` check and a duplicate returns 500 from the unique constraint | Dev: PUT a date row, check for a 500 and whether the row changed |
| M9 | **Special session added after the first daily resolve is invisible all day** (`broker_apis.py:2564-2565`, `market_status.py:243`): a Muhurat/early close added at 10:00 gets 409 from the order gate until a restart; conn_service sees it immediately; there is no admin CRUD or cache-invalidate path for `market_special_sessions` | |
| M10 | **Admin NAV compute overwrites EOD** (`nav.py:645`, `:1332`): a manual `/nav/compute` after the scheduled EOD, or at 00:xx for the next calendar date, upserts with no market-phase guard and no `NAV_KEY`; only the understated case is guarded | |
| M11 | **Held-order release when the exchange is closed** (`order_release.py:729,808`, `chase.py:840`): row left OPEN, `hold_json` cleared, no broker order; the stuck-OPEN sweep (U) is the only recovery | |
| M12 | **Operator CLI P&L syncs bypass the session-roll gate**; a manual run before the 08:00 prev_close marker double-counts realised profit into NAV (`pnl_sync_guard.py:1-30`) | |
| M13 | **A same-day `market_segments` YAML edit needs a restart of both API and conn_service** (`utils.py:46-54`); the `is_any_segment_open` docstring says otherwise | |
| M14 | Minor: the MCX DST sync is `source='system'`-only, so the first operator PUT silently disables it; draft create has no dedup or market gate; `fresh=1` pre-open residual gap (documented); malformed `extra_trading_days` entries are silently skipped with a log and PATCH does not validate (`date_time_utils.py:89`) | |

### F.7 Not reviewed / not verified

`_start_kite_ticker` in `app.py`, the loss-agent conditions, `trigger_close_snapshot` beyond `sc.py:20-62`, and the frontend `marketHours.js` duplicate. Whether the live `exchange_schedule` DB holds BCD/NCO rows or date overrides is unknown (only the seed was read). `fix_daily_book_prev_close` and `write_nav_snapshot` internals were read line by line in C.2, C.3 and E.1 and the cross-check re-verified them. The cross-check did not read: adapters and `remote_broker._call`, the mid-session NULL-`ltp` row builder (`daily_snapshot_rows.py:174`), conn-service internals, the frontend `marketHours.js`, the Kite/Dhan P&L sync scripts beyond a grep, and Medium/Low rows GAP-30, 31, 35, 37, 38, 40-42, 44, 45, 47-49, 51-56, 58.

Not reviewed (old section 10 scope note): `ticker_watchdog.py`, `warm_tasks.py`, `order_poll`, `trade_fill_poll` internals, `entry_baseline_reconcile`, `dhan_pnl_sync` idempotency and `perf_snapshot` internals (rows UNCLEAR). See also the Not verified lines at the end of E.1 and E.2.

### F.8 Not a gap / informational

The single copy of this list is the "Not a gap / informational" table right after the crosswalk in A.3.

## Resolution log 2026-12-24

Status of the #25 OBS items raised by this review. Fixes are committed on `workshop`, not pushed.
Gap rows in A.3 are unchanged; GAP-79 to GAP-90 were added by the 2026-12-24 literal sweep.

- **OBS-01, fixed.** Commits `16d63799c` (bound background-task cancellation at shutdown),
  `0f9eb5087` (one MCX close clock), `8e4025584` (pre-open pin no longer applies between midnight
  and the 08:00 reset), and `62bcca875` (market-hour literals routed through `market_times` and the
  schedule rows, with a shrink-only ratchet).
- **OBS-02, fixed** in 8e4025584: the pre-open pin no longer applies between midnight and the
  08:00 session reset (that commit carries the OBS-01 tag).
- **OBS-03, held.** Waiting for an operator rule decision. No code change in this round.
- **OBS-04, fixed.** Commits `29dc48f78` (snapshot `as_of` is the newest `captured_at` of the served
  rows) and `445d9c4c6` (closed-hours Model P&L repriced at the snapshot time, not wall clock).

### Sprint 1 of #25, group Snapshots (2026-12-24)

Committed on `workshop`, not pushed. prev_close semantics untouched (GAP-05, GAP-10, OBS-03 stay held).

- **GAP-04, fixed.** The orphan prune runs only for a confirmed broker positions reply (`positions_confirmed`).
- **GAP-72, fixed.** A lifecycle close replay (hydrated `open` with no `close`) passes `market_open=False`
  (`MarketLifecycle.is_replay_close`).
- **GAP-44, fixed.** `write_dhan_derived_pnl_rows` deletes nothing when the account has no groups.
- **GAP-03, fixed.** Holdings/positions fetch failures are reported in `errors`; a failed close snapshot logs
  an alert-tagged `close_snapshot_failed` record and is retried (3 attempts per label per day, then it stops).
- **GAP-01, GAP-12, fixed.** A replayed close and the startup snapshot skip a gate whose settled row exists;
  a replayed NAV write uses the session date.
- **GAP-09, GAP-63, GAP-64, fixed** in `daily_snapshot_upsert.py`: a settled row is never regressed by an
  unsettled or earlier write, `total_pnl` follows `ltp`, every positions/holdings row of an account shares the
  newest `captured_at`.
- **GAP-13, fixed.** Strategy snapshot: trading days only, the stored row is the restart marker, no cold 0.0.
- **GAP-21, GAP-42, not done** in this round (time cap). Superseded by the Sprint 2 section below.

### Sprint 2 of #25, group Closing price and lifecycle (2026-12-24)

Committed on `workshop`, not pushed. The close_price/ltp invariant, GAP-05, GAP-10 and OBS-03 are untouched.

- **GAP-02, GAP-59, fixed by removal (decision for the operator below).** The 08:00 transition no longer
  fetches broker closes or rewrites `daily_book`; `_pcf_transition` only writes the restart marker. The old
  UPDATE could only reach prior-session rows, whose `ltp` is the canonical prev_close, so "fixing its date
  logic" would have overwritten it with Kite's lagging `close_price`. With no job there is no failure path
  and no retry to bound. Open question (with GAP-18): should an exchange-published close ever replace the
  last traded price at close + 15?
- **GAP-74, fixed.** `snapshot_mid_session()` (`helpers/segment_cfg.py`) decides gate-less exchanges (BCD,
  NCO) from their own session config, so they get an EOD `ltp`. No `exchange_schedule` rows added (GAP-29 stays open).
- **GAP-66, fixed.** CDS/BCD pre-open pin follows `currency_hours` (09:00), via the same helper.
- **GAP-49, fixed (hardened).** A reopen probe inside the settle window no longer marks the close as settled;
  the normal reopen path already re-armed the cycle at the reopened session's close.
- **GAP-21, fixed for the two reachable tables.** Sparkline rows and the NAV default target use `session_date_of`.
  Movers (15:30), the order-book snapshot, the strategy snapshot (15:45) and `broker_issue_daily` (a calendar-day
  rollup of events by design) run at fixed daytime clocks and cannot land on D+1; left unchanged.
- **GAP-31, open question (superseded by the estimate-flag section below).**
- **GAP-47, no action.** Row says none unless a 15:45 `ltp` is seen to differ from the close; needs that observation.
- **GAP-42, stopped.** The key is the DB unique constraint `uq_daily_book_day_acct_kind_sym`
  (`models_ops.py`); a trade id needs a migration and a decision on existing prod rows. The `trade_fills` table
  (key broker, account, trade id) already stores per-trade detail, so the operator may prefer to point
  `_exchange_order_map` readers there instead.

### Estimate-flag round (operator 2026-12-24: "best estimate or proxy with * as suffix")

One additive field, `price_estimated: bool = False`, on `PositionRow` and `HoldingRow`. True means the
displayed price is a best estimate or proxy, never a confirmed exchange price; the frontend renders a `*` suffix.
It is distinct from `price_source == "pending_open"`.

- **GAP-31, fixed.** In the equity-segment pre-open window (09:00 until the session opens, on a day the segment
  trades) a live `last_price` that differs from `prev_close` is kept and flagged instead of pinned
  (`_preopen_estimate_mask`, `positions_pending_open.is_segment_preopen_estimate_window`). No live ltp, no divergence, the
  MCX 08:00-09:00 gap and holidays keep the pin. `prev_close` is untouched; Day P&L formulas are unchanged and now
  simply read the live price for flagged rows. The same raw-frame pins feed positions, holdings, firm-nav and the
  performance refresh, so all of them carry the flag/numbers. The source is the raw broker/ticker `last_price`
  (ticker is MODE_LTP; no depth or indicative-equilibrium feed was added).
- **GAP-18, partly done (flag only, no new data source).** A closed-exchange row with no stored settled close
  (`price_source == "snapshot_unsettled"`: the price is the broker's last value) now carries
  `price_estimated=True`. A settled row is NOT flagged: every stored close is the broker `last_price` at close + 15
  and no exchange BHAV/DSP is fetched, so flagging all of them would put a `*` on every closed-hours price; that
  blanket choice is left to the operator (one-line change at `_replace_row_price` / `_hold_tag_closed_row`).
- **GAP-30, fixed (flag only).** Rows the closed-hours snapshot serves under `expiry_freeze` status `frozen` carry
  `price_estimated=True` (`_tag_expiry_frozen_estimates`); no exchange final-settlement price is fetched.


### Sprint 3 of #25, group Calendar (2026-12-24)

Committed on `workshop`, not pushed. Detail: `docs/reference/market-hours-calendar.md` "Calendar sprint".

- **GAP-14, fixed** for the NON-MCX gate (feed holidays overlay the schedule; date overrides still win). MCX not overlaid (evening session); open question: whether an MCX full-holiday list should close the MCX gate.
- **GAP-17, fixed** in the lifecycle (`cds` close 17:00, settle 17:15) and in `is_exchange_open`. Open: direct-ticker-mode 15:31 unsubscribe still includes CDS/BCD (no-op in conn-service mode).
- **GAP-26, fixed** (5-minute expiry plus `invalidate?store=special_sessions`); no CRUD route added. conn_service's own cache is unchanged.
- **GAP-27, fixed** (Tier 1 mirror keeps manual rows; invalidate clears Tier 2).
- **GAP-29, partial.** BCD/NCO now answer from their own session config; no `exchange_schedule` gate rows or migration added (prod-data decision: a CURRENCY gate row for CDS/BCD and NCO in the MCX gate).
- **GAP-32, open question.** The strategy snapshot is gated (GAP-13). NAV still writes on non-trading days by design (the 2026-12-21 carry-forward policy depends on weekend rows); operator rule needed on whether weekend/holiday NAV rows should exist.
- **GAP-36, fixed.** **GAP-52, fixed.** **GAP-54, fixed** (docstring). **GAP-67, fixed.** **GAP-73, fixed** (skip while cold; no estimate applies, no row is written).
- **GAP-77, already resolved** by the GAP-02 removal; pinned by a test.

### Sprint 3 follow-up, operator-approved picks (2026-12-24)

- **GAP-14 MCX, fixed.** A COM date with `morning_session` AND `evening_session` both "Closed" is stored in `market_holidays` under the key `MCX_FULL` (`helpers/mcx_full_holidays.py`, written by the 05:30 refresh) and closes the MCX gate all day (overlay in `exchange_clock_holidays`; a date-override row still wins). An NSE-only holiday, and a COM date whose evening session is Open, leave MCX untouched. The legacy `is_market_open` rule (an evening-closed special-session date is closed all day) is unchanged. Test: `test_mcx_full_day_holiday_2026_12_24.py`.
- **GAP-29, fixed.** `helpers/exchange_schedule_gates.py`, called at the end of `seed_and_warm`, inserts a `CURRENCY` default row (exchanges from the registry's currency group, hours from `currency_hours`, never overwriting an existing row) and appends the registry's commodity exchanges (NCO) to the `source='system'` MCX default row. An operator-edited MCX row (any other `source`) is NOT changed. `_exchange_to_gate` now prefers the gate with the fewest members, so CDS resolves to CURRENCY while the NON-MCX row may still list it. The CURRENCY gate gets the NSE holiday overlay and its snapshot stays lifecycle-owned (`cds:close_settled`; `sessions_with_snapshot_time_now` skips it). Test: `test_exchange_schedule_gates_2026_12_24.py`.
- **GAP-32, fixed.** Weekend/holiday `nav_daily` rows are kept; a clean compute on a non-trading day now carries `[non-trading day: carry-forward of the last session, not a real close]` in the existing `note` column (the understated path already wrote `carry-forward of <date> NAV ...`). No schema change. Test: `test_nav_non_trading_tag_2026_12_24.py`.
- **GAP-18, no change** (only unsettled closes are flagged, as before).
- **GAP-42, stopped.** `trade_fills` stores no exchange order id (it keeps the Kite `order_id`), so it cannot supply the exchange-to-Kite map `_exchange_order_map` builds, and that map is needed exactly for fills missing from `trade_fills`. The history Trades tab returns a `daily_book`-shaped response consumed by the frontend, so repointing it is not a small backend-only change. Options: add `exchange_order_id` to `trade_fills` (migration) or give the Trades tab a `trade_fills`-backed route.
### Sprint 4 of #25, group NAV + Restart (2026-12-24)

Committed on branch `sprint4-nav`, not pushed. Detail: `docs/reference/nav-pnl.md` "NAV write policy and restart sentinels (Sprint 4)".

- **GAP-61, fixed.** `write_nav_snapshot(kind=...)`: only the scheduled run passes `final`; admin compute, `nse:close` and the retired 16:00 task are interim, tagged `[INTERIM]` in `nav_daily.note`, and refused (`written=False`, `protected_final`) once the scheduled run marked the date done and the stored row is clean. `compute_now` now targets the session date.
- **GAP-62, fixed.** A forced write replaces an interim row; a non-interim row is still never downgraded. Open: an interim row can be replaced by a forced UNDERSTATED one (the audit's own proposal); whether a good interim should instead be kept is an operator rule.
- **GAP-06, fixed (estimate, not refusal).** A closed-hours holdings or positions snapshot older than the last trading session adds an `ESTIMATED:` entry to `errors`; the row is still written (never blank), the note carries it, `NavRow.price_estimated` is true so the UI can show a "*", and later writers replace it. Open: should investor unit pricing refuse an estimated row? The carry-forward source query (`nav_phases`) does not yet exclude ESTIMATED rows.
- **GAP-07, fixed.** The scheduled run is keyed on the session date with an absolute trigger (`algo/nav_schedule.py`); the winter 00:10 trigger is honoured after midnight under the session date and the 23:59 clamp is removed. This supersedes the 2026-11-21 operator-chosen clamp by design; the window ends at the 08:00 session rollover. `_task_nav_compute` (16:00) is not started anywhere (dead).
- **GAP-65, fixed.** The probe stamps and dedups on the session date, so the 08:00 prev-close guard no longer sees a post-midnight MCX sentinel as "today".
- **GAP-11, fixed.** NON-MCX sentinel needs a holdings/non-MCX positions row captured at or after the session's NSE close (broad fallback when the boundary is unresolved).
- **GAP-76, fixed (proxy).** The MCX sentinel is also satisfied by any holdings/positions row captured at or after the MCX close, so a day with no MCX positions seeds it. This is a schedule-derived proxy for "the post-MCX-close batch ran".
- **GAP-53, partial.** The startup warm is skipped when the in-process dump is already today's (`instruments_warm_policy`). Open: the dump is process memory only, so a fresh process still downloads once; persisting it (table or file) and intraday points (new table, migration) is a schema decision.
- **GAP-16, partial.** `scripts/deploy_market_guard.py` plus a `deploy.sh` hook: WARNING always in market hours, deferral only with `DEPLOY_DEFER_IN_MARKET_HOURS=1` (default off). Open (operator): what a deferral should do (it leaves new code on disk under the running old process), and whether to keep `rm -f kite_tokens.json` on a conn restart.
- **GAP-37, partial.** Kite cool-off file is read-merge-written under a flock with `os.replace`, and the failure streak persists beside the block (restored only while the block is active; old float-only files still read). `backend/brokers/` change: a prod deploy will restart `ramboq_conn`. Same defect class remains in the Dhan cool-off writes (not touched, scope). The `rm -f kite_tokens.json` on a conn restart is unchanged (operator question above).
- **GAP-42, partial (operator decision 2026-12-24).** `trade_fills` gains a nullable `exchange_order_id VARCHAR(64)` (no index; unique keys untouched, `uq_daily_book_day_acct_kind_sym` unchanged). Migration `_migrate_trade_fills_exchange_order_id` (`database_migrations_trade_fills.py`, run from `init_db` after `create_all`): `ALTER TABLE trade_fills ADD COLUMN IF NOT EXISTS exchange_order_id VARCHAR(64)`; proved twice against a scratch Postgres. Populated by `normalise_fill` (Kite `exchange_order_id`, Dhan raw `exchangeOrderId`, else NULL; Groww derived rows NULL) and by the Console reconcile (the tradebook order id). `_exchange_order_map` now reads `trade_fills` first (rows whose `order_id` is not itself the exchange id) and falls back to `daily_book` for older rows. Older rows are not backfilled. `/api/history/trades` and the frontend are untouched; a `trade_fills`-backed Trades route (per-fill detail, un-collapsed) is still a wanted follow-up. Test: `test_trade_fills_exchange_order_id_2026_12_24.py`.

### Sprint 5 of #25, group Orders and Manual actions (2026-12-24)

Committed on `workshop`, not pushed. Detail: `docs/reference/orders-chase.md` "Sprint 5 Orders and Manual actions".

- **GAP-23 / GAP-75, fixed** (backend `order_idempotency.py` + frontend `idempotencyKey.js`). The ticket sends `X-Idempotency-Key` (one per intent, shared by a double click or immediate retry, fresh after a 1.5 s grace window); the server places once per key, replays the first response to duplicates, frees the key on failure and returns 409 for a reused key with another payload. Process-local (single API worker); a restart inside the 120 s window forgets keys. The existing per-request `request_id` check stays as a second layer.
- **GAP-68, fixed (dedup); market gate deliberately not added.** Draft create replays by key and returns the existing row for an identical draft made within 5 s. A gate would break pre-market planning and the open-time draft sweep, and a draft never reaches a broker. Open question: whether drafts should be refused while the exchange is closed.
- **GAP-08, fixed.** The manual snapshot accepts only today's IST trading day (409 past or non-trading, 422 future). A past date used to plant today's live book under that date and prune its real rows. Repair of a past date stays a SQL task. The explicit `market_open` override is unchanged.
- **GAP-15, fixed.** `release_held_order` refuses (row stays HELD, `reason` names the exchange) while the row's exchange is closed; the auto-release sweep and operator retry after open, and the existing position and price re-validation runs then. Fails open on an internal gate error.
- **GAP-22, fixed.** `dhan_pnl_sync.py` and `kite_console_pnl_sync.py` call `cli_session_roll_refusal()` after their dry-run exit and return 75 before the 08:00 session roll on a trading day; `PNL_SYNC_SKIP_SESSION_ROLL_GATE=1` overrides. The `fallback` verdict (marker never landed) is allowed, as in the background cycle. `derive-pnl` is untouched.
- **GAP-25, partial.** An edit or create of TODAY's dated schedule row that moves `close_time` or `snapshot_time` to a time already past is refused (409). Not done: default (date-less) rows, and re-arming once-per-day sentinels; open question whether an operator may legitimately shorten today's session after the fact.
- **GAP-43, fixed.** PUT and DELETE no longer open a second transaction after `session.get` (commit instead). **GAP-55, fixed.** A PUT on a `source='system'` row that leaves `close_time` unchanged keeps `source='system'`.
- **GAP-70, fixed.** PATCH `market.extra_trading_days` rejects any entry that is not YYYY-MM-DD (400, names the entries) and stores the normalised CSV.
- **GAP-71, fixed.** Agent create and update responses carry `warnings[]` when `fire_at_time` passed more than the 6-minute engine window ago; the frontend toasts them.
- **GAP-69, no change** (documented residual; the audit's own fix is "none until the design changes").
- **GAP-40, open question.** Needs the live check (`trade_fill_reconcile_last` `inserted` vs `present`) and prod data; no code change without it.

### Sprint 6a of #25, group Alerts and notifications (2026-12-24)

Committed on `workshop`, not pushed. Detail: `docs/reference/alerts.md` "Alert delivery restart-safety".

- **GAP-19, fixed.** The close-summary window runs a full hour past midnight under the trading day; a raise mid-send is not retried (no double send).
- **GAP-33, fixed.** The 05:35 marker is written after a successful send; failures retry up to 3 times.
- **GAP-34, fixed.** Late first cycle caught (900 s window); special-session start replaces the seeded time. Operator rule (2026-12-24): the open alert fires per exchange. `market-open-nse` fires only on NSE trading days; a new `market-open-mcx` fires on MCX trading days including NSE holidays (17:00 on an MCX holiday with an evening session). Neither is duplicated or lost on a day both trade.
- **GAP-35, already fixed** by the #48 startup catch-up (no new change).
- **GAP-38, fixed.** Hydration retried each cycle (max 5).
- **GAP-45, verified, no defect.** Dispatch has no replay path; pinned by tests. A dedup key was not added because nothing can replay.
- **GAP-51, fixed.** Marker plus 48 h startup catch-up. One-time effect: the first restart within 48 h after a Sunday send that predates the marker re-sends that digest once.

### Sprint 6b of #25, housekeeping and hard-coded-hours sweep (2026-12-24)

Committed on `gaps-s6b` (from the deployed tip), not pushed. Detail: `docs/reference/market-hours-calendar.md` "Sprint 6b".

- **GAP-80, partly done (consolidation).** `market_times.segment_hours()` / `segment_hours_str()` is now the one reader of a YAML `market_segments` entry's `hours_start` / `hours_end` and owns the single equity fallback; a test fails if any other module repeats a literal `.get("hours_start", "..")`. The YAML values themselves stay (the DST-aware close still comes from `resolve_dst_aware_sessions`). Open question: deleting the YAML windows needs every reader moved to `exchange_clock` and the YAML seed rows of `exchange_schedule` to become the only source (operator decision on the seed/migration path).
- **GAP-81, fixed.** The `"09:15"` / `"15:30"` fallbacks in `calendar_gate.py`, `market_lifecycle.py`, `action_send_market_status.py`, `agent_engine_windows.py` and `snapshot_gate.py` now read `market_times`.
- **GAP-84, fixed.** The seeded `fire_at_time` of `market-open-nse` and the market-status agent come from `market_times` (`NSE_OPEN_STR`, `market_status_report_start()`).
- **GAP-85, fixed.** `POST_MIDNIGHT_GUARD` (02:00) and `HEDGE_WINDOW_START/END` (02:30-04:00) are named in `market_times.py` with the close + 15 min assumption; `session_cycle.py` and `post_market.py` use them.
- **GAP-87, fixed.** One constant per setting default (`EXPIRY_CHECK_DEFAULT`, `CLAUDE_WAIT_DEFAULT`) and one accessor `holiday_refresh_time()` used by the 05:30 loop, its restart catch-up, the grammar metric and the status-report start.
- **GAP-88, no change** (business windows of the Console sync, not exchange hours; the 08:00 already reads `SESSION_RESET`).
- **GAP-82, fixed.** The prior-day model baseline reads `market_times.nse_close_on(date)` (the `exchange_schedule` row for that date, else 15:30) and the 08:00 session starts read `SESSION_RESET`. `snapshot_gate.py` was done with GAP-81.
- **GAP-78, fixed.** The window item was already resolved (`_widest_market_window()` follows `mcx_close_time()`). `fetch_holidays` now maps a gate name (`NON-MCX`) to the real feed key (`NSE`) before any read, fetch or `market_holidays` write.
- **GAP-79, fixed (frontend, plus an additive backend field).** `/api/market/status` carries `sessions: {nse, mcx, cds: {open, close, special}}` (YAML window, MCX DST close, a same-day special session replacing it). `marketHours.js` reads it through `data/marketSessions.js`; the only literal hours left in the frontend gate are that module's `FALLBACK`, used until a status for the current IST date has landed.
- **GAP-20, fixed.** `snapshot_health.check_close_snapshot` runs on `nse` and `mcx` `close_settled`: an ACCOUNT with snapshot rows of any kind (positions, confirmed-empty marker, holdings, funds) in the previous 7 days but none for the session (a flattened segment is not a finding), or at least 80% (min 5 rows) of one gate's rows with `prev_close == ltp`, raises an alert-tagged CRITICAL record (`calendar_alert`, event `close_snapshot_health`, accounts masked). No routing rule was added: an event with no specific rule reaches the catch-all. Uses the lifecycle, no scheduler.
- **GAP-24, fixed (non-destructive).** `_migrate_unique_indexes` adds the missing unique index for `daily_book`, `trade_fills`, `nav_daily`, `strategy_snapshots`, `movers_snapshots` and `order_book_snapshots` only when no unique index on those columns exists and no duplicate rows exist; on duplicates it logs CRITICAL and changes nothing. Open question: the `\d` runtime check on prod (A.4 #4) still decides whether any index was actually missing.
- **GAP-28, fixed (assert only).** `mcx_schedule_assert.check_mcx_schedule_row` runs after the daily DST sync and raises an alert-tagged record (`mcx_schedule_mismatch`, catch-all routing) when the MCX default `regular` row closes before the resolved close or its snapshot is before it. It never edits the row (an operator-edited row stays the operator's).
- **GAP-39, fixed.** The `visitor_log` upsert sets the day total (`greatest`), so restarts and the nightly run no longer inflate `request_count`.
- **GAP-41, fixed.** A bar whose window has not elapsed is not written to `intraday_bars` or its disk copy (the in-memory cache keeps it).
- **GAP-50, fixed.** The aggregation query pins the day to `Asia/Kolkata`, and each nightly run also re-aggregates the previous IST day. The DB `SHOW timezone` check (A.4 #6) is no longer needed.
- **GAP-48, 60, fixed (comments).** **GAP-57, fixed:** one hygiene wall cap (9 h). **GAP-58, fixed:** one TLM cron (16:03 IST weekdays). **GAP-56, fixed:** `claude-market` ticks every 5 min and the wrapper decides "due" from the IST clock (05:45 to 06:45 IST only, once per IST date, at most 3 tries, durable state under `~/.local/state/ramboq`), so the Mac time zone and DST no longer matter and a failing run cannot repeat all day. The plist is not loaded by this change.
- **GAP-86, partly done.** A daily alert-tagged record (`special_session_missing`, catch-all routing) from September to December when no NSE special session is recorded for the year. The 2026 seed is unchanged; adding the row from the exchange circular stays an operator step (no external data source added).
