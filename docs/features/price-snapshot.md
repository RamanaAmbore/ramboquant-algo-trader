# Price snapshot and restart catch-up (#141, sprint S3)

Status: implemented on `feature/price-snapshot`, 2026-12-28; not run live. Sections 2-3 describe
the code before the change; section 8 is what was built and takes precedence over section 4.
Tests: `backend/tests/test_price_snapshot_{characterisation,capture,readers,repair,fo_hours}_2026_12_28.py`.
Tags: [T] pinned by that file, [C] code read only. Paths are under `backend/api/` unless noted.

## 1. Admin rules (#141)
1. At the close save the price; overwrite it 15 minutes later. Applies to every Pulse symbol.
2. Until 08:00 of that exchange's next open day, a missing price is fetched and stored, symbol by symbol, after any restart. A late fetch writes price only. A failed or zero fetch never overwrites.
3. At 08:00: previous close = stored price, LTP = previous close, day P&L and day change 0.
4. NSE 09:00-09:15 shows the indicative price, marked estimate. MCX stays flat until 09:00.
5. After the open: live price; previous close stays the stored snapshot (never the broker close field).
6. Down for the whole closed period: broker previous close, marked `*`. Still missing at 08:00: last stored price, `*`.
7. Closed market: live ticks ignored until 08:00 of the next open day.
8. Winners/losers belong to the close set, with price and sparkline.

## 2. Today, by symbol class
| Class | Own market open | Own closed, another open | All closed, to 08:00 | 08:00 to own open | NSE pre-open |
|---|---|---|---|---|---|
| Held positions | broker + ticker; prev_close from `daily_book.ltp` (`routes/positions.py:1541`) | broker path, closed rows overlaid from `daily_book` (`:1333`, `:1044`) | `daily_book` (`:2294`, `:600`) | pinned (`:1652`) | live ltp as estimate (`routes/positions_pending_open.py:22`) |
| Held holdings | same, `routes/holdings.py:425` | `daily_book` (gate is NSE only, `routes/holdings.py:1056`) | same | pinned (`:539`) [T] | as positions |
| Watchlist only | broker `last_price`, `ohlc.close` (`routes/watchlist.py:503`, route `:1639`) | broker; no closed gate | broker; no closed gate | not pinned [T] | broker, no marker |
| Winners/losers | live quote, broker close | NSE rows of the same date from `movers_snapshots` | latest `movers_snapshots` row (`routes/watchlist.py:325`) | same stored pair, day % unchanged [T] | same |
| Roots (index, futures underlying) | batch quote, broker close (`frontend/src/lib/data/pulseLoad.js:240`) | broker live [T] | in-memory last-good (`routes/quote.py:522`) | as watchlist | broker |
| CDS/BCD, NCO, MCX | as their class | as their class | as their class | pinned only if held | n/a |

Writers today:
- Close and close+15: lifecycle handlers write the whole book and the sparklines (`algo/market_lifecycle_handlers.py:62`). Movers only at `nse:close` (`:257`).
- Sparkline set: watchlist, holdings, positions. No movers (`algo/daily_snapshot.py:1461`) [T]. Its `ltp` is the last daily bar, not the closing quote [C].
- Restart: SessionGuard (`background_tasks/session_cycle.py:541`, `:577`), a whole-book startup snapshot (`:896`), and lifecycle audit replay (`algo/market_lifecycle.py:369`).

## 3. Gaps
| # | Gap | Proof |
|---|---|---|
| G1 | MCX recovery step stops at 02:00 | [T] |
| G2 | NSE recovery step compares clock time, so does nothing after midnight | [T] |
| G3 | Startup snapshot covers held books only while the session date is a trading day: Friday's miss can be filled until Saturday 08:00, not on Sunday or Monday before 08:00 | [T] |
| G4 | Completeness is per gate (NSE, MCX), never per symbol: one row per gate suppresses the startup snapshot | [T] |
| G5 | A recorded close whose +15 write was missed is marked settled and never written by replay | [T] |
| G6 | Close never recorded is replayed only if within 26 h | [T] (query bound) |
| G7 | Watched-only symbols and roots have no stored price; previous close is the broker field | [T] watchlist, [C] roots |
| G8 | 08:00 reset (LTP = previous close) is not applied to watched symbols | [T] |
| G9 | Movers: stored broker previous close, no 08:00 rebase, no sparkline, no MCX movers snapshot | [T] first three items, [C] MCX |
| G10 | Startup snapshot writes quantity and P&L too, not price only | [C] |
| G11 | A forced movers snapshot run after midnight is dated by the wall clock; `nse:close` replay has no guard for movers | [T] date, [C] replay |
| G12 | A mixed NSE+MCX batch quote after 15:30 takes the live path for NSE symbols too | [T] |
| G13 | Browser writes every SSE tick it gets; no closed-market filter (`frontend/src/lib/data/quoteStream.js:167`). The ticker being unsubscribed is the only guard | [C] |
| G14 | A held symbol whose last session was never snapshotted takes the older `daily_book.ltp` as previous close (no lower date bound) | [T] holdings, [C] positions |

A zero or missing price already cannot replace a stored `daily_book.ltp` (`tests/test_daily_snapshot_upsert_coalesce.py`: NULL by behaviour, zero by SQL text). Positions override and pin are already covered by `test_coalesce_to_ltp_fix.py` and `test_pending_open_pin.py`.

The #141 comment on restarts is only partly right: G1 and G2 are true for the SessionGuard steps, but the startup snapshot still writes the held book between 02:00 and 08:00 when a gate has no row (G3 limits it).

## 4. Proposed design
### Storage
New table `price_snapshot(exchange, symbol, session_date, price, captured_at, settled, source, estimated)`,
primary key `(exchange, symbol, session_date)`. Keep 30 days.
- `symbol` is the resolved contract (never a virtual root), so MCX/CDS rollover cannot mix contracts.
- `price` NULL means "in the set, not yet priced". This is the per-symbol completeness record.
- Upsert: a NULL or zero never replaces a value. A settled value is replaced only by a settled one.
- Held symbols, precedence by session and exchange: (1) `daily_book.ltp` for the last completed session; (2) `price_snapshot` for that session; (3) the latest older price, marked `*`. Step 2 extends the protected prev_close read (Q6).
- A late fetch writes only this table, so no quantity-less `daily_book` rows exist.
- Rejected: synthetic `daily_book` rows (key has no exchange; risk of leaking into NAV, P&L and sentinel queries); `movers_snapshots` (one JSON blob per date, NSE only, 7-day purge).

### Market cycle tasks
| Task | Stage, `days` | Window end (`until`) | Work |
|---|---|---|---|
| `price_close_{nse,cds,mcx}` | close stages, `nse_open` / `cds_open` / `mcx_open` | 08:00 next day | freeze the symbol set as NULL rows, fetch, write; NCO with MCX |
| `price_settle_{nse,cds,mcx}` | same, from close+15 | 08:00 next day | overwrite with `settled`; a missed run shows in the run record (G5) |
| `price_fill` | `0530-all-start`, `every_day` | 08:00 next day | last session of each exchange: fetch rows still NULL |

- Framework facts: FILL may start late until the later of its window and midnight of its cycle date (`algo/market_cycle.py:76`), and only today's and yesterday's cycle dates are read (`:336`).
- So every body must itself refuse a fetch after 08:00 of that exchange's next open day; otherwise a Monday 10:00 restart would store a live price as Friday's close.
- A 02:00-05:30 restart is covered by yesterday's close and settle tasks (window to 08:00). Weekends and holidays are covered by each day's `price_fill`.
- A finished task does not reopen. A symbol watched or bought after the close is fetched by the resolver on first read and stored under the last session.
- Set at the close: held, watchlist, roots and that session's winners/losers. FILL's 40 x 30 min attempt budget is to be checked in step 2.
- Fetching and book writing call existing functions (`broker.quote` path, `snapshot_daily_book`, `snapshot_sparkline`, `_force_movers_snapshot`). The sparkline universe gains the frozen set.

### Read side
One resolver, `price_for(exchange, symbol, now)`, returns ltp, prev_close, estimated:
closed until 08:00 of the next open day: stored price, previous day's stored price as prev_close;
08:00 to open: both = stored price (NSE from 09:00: indicative, estimated); open: live ltp, stored prev_close.
Used by watchlist quotes, batch quote, movers, and the existing held-row pins. SSE drops ticks of closed exchanges (rule 7). Calendar answers come from `market_status_resolver` (#142).

### Deleted in the same step (one mode)
- `_sg_recover_nonmcx_snapshot`, `_sg_recover_mcx_snapshot`, `_ds_startup_snapshot` (replaced by the tasks; a whole-book catch-up inside the close tasks calls `snapshot_daily_book`, see Q2).
- `_nse_snapshot_as_live_dict` and the off-hours movers branch, the batch-quote last-good warm (`_maybe_warm_closed_hours_quotes`), the watchlist `ohlcv_daily` price substitution.
- The characterisation tests of these paths change with them.
- Not in S3: lifecycle replay and close handlers (S8, #139/#135), 08:00 reset job (S5, #133).

## 5. Consumers affected
| Consumer | Effect |
|---|---|
| NavStrip (`PositionStrip.svelte`, `NavBreakdown.svelte`) | held figures keep the same source; fills gaps; verify 0 day P&L at 08:00 |
| Dashboard | positions, holdings, movers, NIFTY batch quote all read the resolver |
| Derivatives | underlying spot and leg ltp become frozen/pinned when closed; payoff and greeks use it |
| MarketPulse | every row class; browser previous-close priority (position/holding 3, pulse/watch 2, mover 1) must give the same value from all sources |
| Holdings, positions, Performance page | only rows that had no snapshot price change |
| Order ticket, depth, SymbolPanel | price prefill shows the stored price when closed |

The browser day boundary is midnight IST (`symbolStoreArbitration.js:89`), not 08:00. An already open page at 08:00 needs one observed check.

## 6. Questions for the admin
| Q | Question | Recommendation |
|---|---|---|
| Q1 | Rule 6 uses the broker previous close, rule 5 forbids it. Allow it for a full outage? | Yes, only then, `source='broker'`, shown with `*` |
| Q2 | "Price only" for late fetches: a position traded and never snapshotted would be missing from the closed-hours grid. May the close task still write the whole book late? | Yes, only for an account with no book rows for that session; otherwise price only |
| Q3 | 08:00 to 09:15: winners/losers all read 0%. Keep yesterday's names on screen? | Keep the names, show 0% until prices move |
| Q4 | NSE holiday with MCX evening open: NSE stays on the closed-period values (yesterday's day change) all day, no 08:00 reset? | Yes, the reset is per exchange |
| Q5 | Stored price for MCX/CDS front month after rollover: a new contract has no stored price | Fetch it in `price_fill`; until then broker previous close with `*` |
| Q6 | For a held symbol whose last session is missing from `daily_book`, may the stored late price replace the older `daily_book.ltp` as previous close? (extends the protected rule) | Yes, in that case only |

## 7. Not verified
No live run, no server or DB check. Frontend behaviour is code read. The `:line` cites for route branches are code read unless tagged. SessionGuard, replay and startup tests stub the clock, DB and writers; calendar rows are stubbed, so holiday handling in `exchange_clock` is not exercised here.

## 8. As built
(#187, section 9: a broker previous close shown because nothing is stored is now marked `*`.)
Decisions: Q2, Q3, Q4 yes. Q1 and Q6 not approved: a full outage keeps the broker previous close
unmarked, and a held symbol's previous close is still only `daily_book.ltp` (an older one when the
last session has none). Q5: the new front-month contract is fetched; its previous close stays the
broker value until a session of it is stored.

| Piece | Where |
|---|---|
| Table (30 days), upsert rules in SQL | `models_price_snapshot.py`, `persistence/price_snapshot_store.py` |
| Session, 08:00 cutoff per exchange family (NSE cash, NFO F&O, CDS, MCX) | `algo/price_session.py` |
| `price_close_*`, `price_settle_*`, `price_fill` (stage `1545-nfo-close` for F&O) | `algo/market_cycle_close.py`, body `algo/price_capture.py` |
| Readers (watchlist, batch quote, movers, ticks) | `helpers/price_for.py` |

- **F&O hours (#140).** NFO/BFO are their own family: close from `derivatives_hours` (15:45, date
  rows included), settled from close+15, ticks and quotes live until then; NSE/BSE stay on 15:30.
  An expiring index contract stops at 15:30; its price no longer moves and is taken with the family.
  The 08:00 rules, the 09:00 indicative one included, are the same as cash.
- **Held book, repair (quantity and P&L).** `price_settle_*` and `price_fill` run the book step
  first (`complete_held_book`, the real `snapshot_daily_book`), then prices, then the fill; a failed
  step does not stop the next. From close+15, only while every family (F&O included) is shut, and
  while no exchange has completed a later session. A run that finds a market open writes no book;
  a later family's run or `price_fill` does:
  - an account with no rows of the session, until 08:00 of the next open day;
  - an account whose positions predate that family's close or the F&O close, or whose holdings
    predate the NSE close (the close write was missed), only before the 08:00 that ends the
    session's own day. A confirmed-empty marker counts as a positions write. Settled rows keep
    their values (upsert rule).
- **Held book, price fill.** Rows still without `daily_book.ltp` take the stored price, same 08:00
  limit. This price-only fill of a family's own rows, after its own close+15, is the one book write
  that runs while another market is open. A stored `ltp`, quantity and P&L are never changed by this step.
- A settle retry asks only for prices not yet final; an answered batch is kept when a later one
  fails; an unreadable calendar fails the run so it is retried.
- A symbol first read after its close is stored from that fresh quote; cached or substituted values
  are never stored.
- Just after a close, before the store is written, rows show the live value (never an older price).
- Held rows are matched on exchange and symbol. An NSE-only batch in the pre-open is quoted live.
- While NSE is closed and MCX open, the NSE names are those of the last NSE session.
- Winners/losers: the row carries `direction`, so a name keeps its side while the change reads 0.

Not covered (G5, cash and F&O alike): a process that records a close and is away at close+15 gets no
settled rewrite of the book from the lifecycle; rows the cash pass flagged settled at 15:45 keep
their F&O values.

Deleted: `_sg_recover_nonmcx_snapshot`, `_sg_recover_mcx_snapshot`, `_ds_startup_snapshot`,
`startup_snapshot_guard.py` (an unloaded schedule makes the new tasks wait).

Kept, although section 4 listed them: the closed-hours quote warm (also the only source of open,
volume and OI after a restart), the watchlist `ohlcv_daily` substitution (rows with nothing stored),
the off-hours movers branch (supplies the names). The close handlers and replay are S8.

Not done: MCX winners/losers have no stored close set of their own (G9, MCX part); an already open
browser page at 08:00, the `symbols.*` gainers/losers scope of agents (reads the movers without
the stored prices) and the midnight day boundary in `symbolStoreArbitration.js` are unchecked;
`price_estimated` now reaches the symbol store from the quote and mover publishers; the drawn
`*` was not checked in a browser. `frontend/e2e/pulse_movers_preopen_side.spec.js` passed (mocked
APIs, desktop and mobile-portrait, 2026-12-29, after the workshop merge).

## 9. One price reader (#187)

- `helpers/price_for.resolve` is the only source of a displayed price and previous close. Watchlist,
  batch quote, single quote, movers (and the `symbols.*` agents), option spot, chain and strategy
  closed legs read it. A new reader calls it; the broker `ohlc.close` reads are counted by a
  shrink-only rule in `tests/test_ssot_guards.py`.
- A `daily_book` row's session comes from `captured_at` on its exchange's calendar. A row captured
  while the exchange traded, an exited row (qty 0) and a row whose `ltp` is flagged
  (`payload_json.snapshot_extras.ltp_source`: `broker_close`, `exit_vwap`) are never a price.
- Order for a session: book row, `price_snapshot`, older value marked `*`, broker close marked `*`.
  Q6 stands: a held row with no price, or a session with no book at all, keeps the older
  `daily_book.ltp` before the snapshot.
- A sparkline series ends at its symbol's session: today's daily bar is normally not in
  `ohlcv_daily`, so the stored session price is appended; with none, the series is not written.
