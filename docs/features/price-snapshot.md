# Price snapshot and restart catch-up (#141, sprint S3)

Status: design brief, 2026-12-28, awaiting admin approval. No production code changed.
Tests of today's behaviour: `backend/tests/test_price_snapshot_characterisation_2026_12_28.py`.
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
| Class | Market open | Close to 08:00 | 08:00 to open | NSE pre-open |
|---|---|---|---|---|
| Held positions | broker + ticker ltp; prev_close from `daily_book.ltp` (`routes/positions.py:1541`) | `daily_book` rows (`routes/positions.py:600`) | pinned to prev_close (`routes/positions.py:1652`) | live ltp kept as estimate (`routes/positions_pending_open.py:22`) |
| Held holdings | same, `routes/holdings.py:425` | `routes/holdings.py:284` | pinned (`routes/holdings.py:539`) [T] | same as positions |
| Watchlist only | broker `last_price` and `ohlc.close` (`routes/watchlist_quotes.py:145`) | watchlist route always calls the broker (`routes/watchlist.py:505`); batch quote serves in-memory last-good only when every requested exchange is closed (`routes/quote.py:696`, `:522`) | not pinned, broker close [T] | broker quote, no marker |
| Winners/losers | live quote, broker close | `movers_snapshots` row, NSE only, one per date (`routes/watchlist.py:153`, `:325`) | same stored ltp and prev close, day % unchanged [T] | same |
| Roots (index, futures underlying) | batch quote, broker close (`frontend/src/lib/data/pulseLoad.js:240`) | as watchlist | as watchlist | as watchlist |
| CDS/BCD, NCO, MCX | as their class above | as their class above | pinned only if held | n/a |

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
| G4 | Completeness is per gate (NSE, MCX), never per symbol | [T] |
| G5 | A recorded close whose +15 write was missed is marked settled and never written by replay | [T] |
| G6 | Close never recorded is replayed only if within 26 h | [T] (query bound) |
| G7 | Watched-only symbols and roots have no stored price; previous close is the broker field | [T] watch row, [C] roots |
| G8 | 08:00 reset (LTP = previous close) is not applied to watched symbols | [T] |
| G9 | Movers: stored broker previous close, no 08:00 rebase, no sparkline, no MCX movers snapshot | [T] first three items, [C] MCX |
| G10 | Startup snapshot writes quantity and P&L too, not price only | [C] |
| G11 | A replayed `nse:close` refetches movers at restart time and dates them with the wall clock | [C] |
| G12 | A mixed NSE+MCX batch quote after 15:30 fetches NSE symbols live | [C] |
| G13 | Browser writes every SSE tick it gets; no closed-market filter (`frontend/src/lib/data/quoteStream.js:167`). The ticker being unsubscribed is the only guard | [C] |

The #141 comment on restarts is only partly right: G1 and G2 are true for the SessionGuard steps, but the startup snapshot still writes the held book between 02:00 and 08:00 when a gate has no row (G3 limits it).

## 4. Proposed design
### Storage
New table `price_snapshot(exchange, symbol, session_date, price, captured_at, settled, source, estimated)`,
primary key `(exchange, symbol, session_date)`. Keep 30 days.
- `symbol` is the resolved contract (never a virtual root), so MCX/CDS rollover cannot mix contracts.
- `price` NULL means "in the set, not yet priced". This is the per-symbol completeness record.
- Upsert: a NULL or zero never replaces a value. A settled value is replaced only by a settled one.
- Held symbols: `daily_book.ltp` stays the source (protected prev_close rule). The reader uses `price_snapshot` only when `daily_book` has no price for that symbol.
- A late fetch writes only this table, so no quantity-less `daily_book` rows exist.
- Rejected: synthetic `daily_book` rows (key has no exchange; risk of leaking into NAV, P&L and sentinel queries); `movers_snapshots` (one JSON blob per date, NSE only, 7-day purge).

### Market cycle tasks
| Task | Stage, `days` | Work |
|---|---|---|
| `price_close_nse` | `1530-nse-close`, `nse_open` | freeze the symbol set (NULL rows), fetch, write; again at close+15 with `settled` |
| `price_close_cds` | `1700-cds-close`, `cds_open` | same |
| `price_close_mcx` | `2330-mcx-close`, `mcx_open` | same; NCO with it |
| `price_fill` | `0530-all-start` onward, `every_day` | for each exchange's last session, fetch rows still NULL; retry until 08:00 of its next open day |

- Set at the close: held, watchlist, roots, and that session's winners/losers (frozen by the NULL rows).
- `price_fill` is `every_day` because the framework looks at today and yesterday only; a Friday-to-Monday gap is filled by Saturday's and Sunday's runs. It also adds symbols watched or bought after the close.
- Restart: the FILL kind gives a new attempt per restart. Its 40 x 30 min budget and late-start end must be checked in step 2.
- Fetching and book writing call existing functions (`broker.quote` path, `snapshot_daily_book`, `snapshot_sparkline`, `_force_movers_snapshot`). Sparkline universe gains the frozen set.

### Read side
One resolver, `price_for(exchange, symbol, now)`, returns ltp, prev_close, estimated:
closed until 08:00 of the next open day: stored price, previous day's stored price as prev_close;
08:00 to open: both = stored price (NSE from 09:00: indicative, estimated); open: live ltp, stored prev_close.
Used by watchlist quotes, batch quote, movers, and the existing held-row pins. SSE drops ticks of closed exchanges (rule 7). Calendar answers come from `market_status_resolver` (#142).

### Deleted in the same step (one mode)
- `_sg_recover_nonmcx_snapshot`, `_sg_recover_mcx_snapshot`, `_ds_startup_snapshot` (replaced by the tasks; a whole-book catch-up inside the close tasks calls `snapshot_daily_book`, see Q2).
- `_nse_snapshot_as_live_dict` and the off-hours movers branch, the batch-quote last-good warm (`_maybe_warm_closed_hours_quotes`), the watchlist `ohlcv_daily` price substitution.
- The three restart tests in the characterisation file change with them.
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

## 7. Not verified
No live run, no server or DB check. Frontend behaviour is code read. SessionGuard, replay and startup tests stub the clock, DB and writers; calendar rows are stubbed, so holiday handling in `exchange_clock` is not exercised here.
