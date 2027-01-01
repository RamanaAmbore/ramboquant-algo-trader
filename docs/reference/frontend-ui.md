# Frontend stores, Pulse, derivatives grids, payoff, currency

Moved verbatim from CLAUDE.md on 2026-12-15 (see CLAUDE.md "Reference index"). Read when working on this area.

## Hard rules

**One book, one row selector (#187)** — Positions, holdings and funds are fetched once, by `positionsStore` / `holdingsStore` / `fundsStore`. No page or grid fetches them itself or keeps a second copy.
- Per-row day P&L, lifetime P&L, %, qty and avg come from `selectPosition` / `selectHolding` ([bookRows.js](../../frontend/src/lib/data/bookRows.js)); totals (all, by account, by root, by filter) from `sumRows` / `totalsBy` / `summaryRows` / `moverRows`. `portfolioStore` applies the selector; surfaces read its rows. No local `reduce` over P&L.
- Lifetime P&L and holdings Day P&L use one LTP, the symbolStore tick (polled `last_price` when there is none). Exceptions that keep the polled figure: positions Day P&L, a position opened today (so it equals its Day P&L), sim/paper books, draft and provisional legs.
- A row takes the tick only while its own exchange is open (`segmentOpenForExchange`, gated inside `bookRows.js`; a holding with no exchange counts as NSE). Closed, value, lifetime and Day P&L all come from the polled snapshot row.
- Sign-out calls `sealCache()` after `logout()` and then loads the page afresh, so no pending cache write or in-memory row survives.
- Labels: the same number has the same name on every surface. "Chg %" is a price change, including a holdings symbol row (Performance, Pulse). "Day %" is day P&L over previous value where it can differ from price change: positions, account and TOTAL summaries, `day_pnl_pct` of positions, the dashboard "DAY % (MV)" stat. Both come from `PCT_LABELS` ([pctLabels.js](../../frontend/src/lib/data/pctLabels.js)); never type either in a header, tooltip or CSV (guard: `pctLabels.test.js`).
- Names (#206): one name per figure on every surface, CSVs included; abbreviations of that name are fine where space is short (Mdl/Model, Avl/Avail, Exp/Expiry). Day "Day P&L" and "Day Mdl P&L"; lifetime "P&L"; payoff lifetime "Mark P&L" / "Model P&L"; funds "Live Cash", "Total Cash" (live + long-option premium), "Opening Bal" (start of day), "Avl.Margin"; "P.Close", "LTP"; spelling "Realised". Shared strings: [columnLabels.js](../../frontend/src/lib/data/columnLabels.js) (guard: `columnLabels.test.js`).
- Guards: `derivationSsotGuards.test.js`; parity across surfaces: `bookRows.test.js`.

**One quote per contract on order screens** - Price requests queue at the broker (about 1/s), so a duplicate or price-driven request delays orders.
- Ticket depth polls only through `orderQuoteStore` (`data/orderQuoteStore.svelte.js`): one poller per `EXCHANGE:SYMBOL`, one request in flight, next poll after it settles. Chain rows publish real depth into the same entry. In memory only; `symbolStore` stays the LTP owner.
- Display polls (depth, chain, chain spot) skip while a place or modify request is in flight (`order/orderPriority.js`).
- The margin preview is keyed on order inputs, not on the quote: a typed price re-runs it, an auto-filled price only on a material move (`order/marginBasis.js`), and a figure priced at an earlier quote carries `*`. Server preflight at submit is unchanged.
- A slow chain request is awaited (30 s), never aborted and re-issued; chain polls stop while the tab is hidden.
- Spec: `e2e/order_quote_request_rate.spec.js`.

**One NAV source (#187)** — NAV figures come from `navStore` ([navStore.svelte.js](../../frontend/src/lib/data/navStore.svelte.js)); only it (and `api.js`) calls the NAV endpoints, and the server stays the authority for NAV formulas. Formulas and the Day % rule: [nav-pnl.md](nav-pnl.md) "One NAV store".

**One spot and one days-to-expiry for risk figures (#187)** — EV, POP, the σ band, BE distance and Dist σ use the live anchor spot (the strategy's own spot only while it is stale for the selection) and fractional days to the contract's close (EV and POP: the FARTHEST option expiry, the backend's `T_yrs_shared`): `riskBasis()` / `evPopOnBasis()` ([riskMath.js](../../frontend/src/lib/data/riskMath.js)), `legLiveSpot()` ([legsDecisionColumns.js](../../frontend/src/lib/data/legsDecisionColumns.js)). `risk.pop` / `risk.ev` from the response stand in only when spot or IV is missing; past expiry both show "—". MCX drift is 0, as in the backend.

**No static help or count text in the UI (operator, standing)** — Explanations, how-to sentences, formula footnotes, chart captions and row/order counts ("N bars", "showing N of M", "N saved") never take a line or footer of their own.
- Put the text behind the shared `InfoHint` (`popup`; the default mode expands inline) on the card title, column header or count badge. In a `CardHeader` it goes in the `left` snippet. A `title` attribute alone is only for desktop-only extras, since touch cannot reach it. Delete text that carries no information.
- A bare number badge may stay; its words go in the hint. A truncated list marks the badge (`300+`) and says what is missing in the hint.
- Never hide: errors, warnings, safety notices (market closed, stale data, mode, HALT, missing data), validation, one-time-secret notes, empty states, live values.
- Above `--z-tooltip` (the shortcut cheat-sheet) use inline mode.
- Guard: `lib/__tests__/noStaticHelpText.test.js` and `e2e/no_static_help.spec.js`.

**Order pills and cards are one size** — Every order status pill, on the order card and the chase rows, is `.algo-status-pill` (fixed width, one line; a long status gets a short label or an ellipsis, full text in `title`). Every order card is three fixed lines under its header, none reserved blank: two one-line chip rows (`.oc-chips .oc-row`: numbers, then how it was placed; a row never wraps; one too long for a phone swipes sideways behind a faded edge, quantity and price stay in view) and `.oc-actions-slot` (buttons, time, note; the note is clamped, full text in `title`). Type, product, variety and validity share one chip; a partial fill is the quantity chip (`partial: 10/30`); a narrow card shows only the IST time. Full screen grows the list container, never a single card or row. Spec: `e2e/order_pill_card_size.spec.js`.

**Chart text never scales (#178)** — Every hand-rolled SVG chart with text draws 1 viewBox unit = 1 CSS px: `use:chartSize` ([chartSize.js](../../frontend/src/lib/actions/chartSize.js)) reports the box, and viewBox and geometry follow it, so full screen grows only the plot.
- The measured element's CSS height must not come from the viewBox (fixed height, flex fill, or `aspect-ratio`).
- Stored pixel positions (hover, pin) are cleared on size change, or derived from the data point (payoff).
- A narrow plot drops labels (`fitLabels`), never shrinks them. Textless sparklines use `vector-effect: non-scaling-stroke` instead.
- Spec: `e2e/chart_text_size.spec.js`.

**Column widths are user-adjustable on every grid** — A new grid needs a stable `data-colw="<id>"` on its container. Code: `lib/data/columnWidths.js` (store, ag-Grid) and `lib/actions/resizableColumns.js` (tables, CSS grids; applied once on `<body>` by the root layout).
- ag-Grid: pass the grid to `syncGridRowHeightVar(el, grid)` or call `attachColumnWidths(grid, el)`.
- `<table>`: the attribute is enough (first thead row is the header).
- CSS grid: header cells carry `data-col="k"` and the track is written `var(--cw-k, <default>)`.
- Only resized columns are stored (`rbq.colw.<id>`). Double-click a header edge resets one column; the card "Default size" button (shown in fullscreen) resets the grids in that card. Escape does not.
- A Vitest (`__tests__/data/columnWidths.test.js`) fails on an unwired `<table>` or `createGrid`.
- The drag handle is at most 30% of its column and is the header's first child: a header control (tooltip label, sort button) paints above it, and a handle scrolled under a pinned column cannot be grabbed.

**Days to expiry has two conventions, no third (#68, #149)** — Labels (Chain expiry chip, chart front-month chip) show whole IST calendar days via `calendarDaysToExpiry()` (`dateFormat.js`): 0 only on expiry day. Math (Legs Dist σ; the payoff stat is backend-computed) uses fractional days to the contract's own close via `resolveExpiryCloseDateTime()` (`data/mcxCloseTime.js`). Never floor 24h blocks to a close time and never assume 15:30.

**Polling cadence comes from `/api/settings/polling` (#91)** — The layout reads `polling.*` through `fetchPollingSettings()`; `/api/admin/settings` is 403 for trader and partner sessions. `pulse.tick_interval_ms` is not in that endpoint, so those sessions keep the Pulse default tick.

**Classify MCX with `MCX_ALL_ROOTS`, not `MCX_COMMODITIES` (#94)** — `MCX_ALL_ROOTS` (`data/underlyingRoots.js`) mirrors the backend `_MCX_COMMODITIES` and `MCX_AGRI_COMMODITIES` its Agri block; a Vitest reads the Python file and fails on drift. `MCX_COMMODITIES` is only the actively listed subset (backend `MCX_VIRTUAL_ROOTS`). Known gap: the backend has no agri close, so its DTE for agri roots runs to the evening close.

**Role and caps follow the signed-in identity (#151)** — `bootstrapRBAC()` ([rbac.js](../../frontend/src/lib/rbac.js)) subscribes to `authStore` once and re-resolves `/whoami` on every token change. Sign-in navigates without a reload, so a one-shot fetch left the previous (demo) role in place and hid cap-gated controls.
- Invariant: a failed or empty `/whoami` falls back to the signed-in user's role and retries; `userCapsReady` never goes back to false (that would unmount the page and lose typed text).

**Account order in grids is the configured display order (#79)** — `compareAccountsBy(orderMap)` (`$lib/account`) is the one comparator. `pairGroupSort`, `sortRowsByAccountOnly` (`data/pairGroupSort.js`) and `planToBandRows` (`data/expiryClosePlan.js`) take the order map as an argument; callers pass the subscribed `accountDisplayOrder` value so deriveds re-run. Unknown (and masked) accounts sort by id after configured ones; a blank account sorts last in Paired/Pulse and first in Legs. MarketPulse re-runs `postSortRows` when the map arrives.

**Cross-account aggregates must not freeze on single-account degradation (2026-09-29)** — Frontend totals use include-not-exclude aggregation: they sum every non-TOTAL row actually present, including stale accounts' substituted LKG values, and never freeze to a remembered scalar.
- `fundsAggregate.js` (`sumMarginAvail`, `sumMarginTotal`, `sumLiveCashTotal`) returns `null` only when `fundRows` is null/empty; `PositionStrip.svelte` `fmtMoney()` renders `null → '—'`.
- Invariant: a per-account stale flag never blocks the cross-account aggregate or causes a false 0.
- **Read the backend TOTAL row (#76)** — `fundsStore.value` stays stripped of TOTAL; `getFundsTotalRow()` (`data/marketDataStores.svelte.js`) holds it. Margin avail/total (`sumMarginAvail`/`sumMarginTotal`), the NavBreakdown M totals and collateral (only when the account filter covers every funds row, `totalForScope`) and the ticket's all-accounts funds entry (`buildFunds().total` via `fundsFor`, issue 187) read it; rows are summed only while no TOTAL exists (cold start from disk cache). Live cash is still summed: the backend TOTAL lacks `liveCashOf`'s per-account `cash` fallback, and it serves no subset totals.

**Reactive safety (state_unsafe_mutation prevention)** — Never call `get(store)` directly inside `$derived(...)`. Always wrap in `untrack()` or use `safeRead(store)` from `frontend/src/lib/utils/safeRead.js`. For symbol data, use `liveSnap(sym)` from `symbolStore.svelte.js`. The `state_referenced_locally` compiler warning surfaces these at build time — do NOT suppress it globally; add per-line `svelte-ignore state_referenced_locally` with a one-line justification comment at each suppression site.

**Module-level fetch caches must never cache a failure as a truthy empty result (2026-09-30, commit 85ca09f5)** — A "fetch once, cache forever" module variable must not memoize a failed fetch's `[]` as a valid answer.
- Fix pattern: on a thrown exception leave the cache at `null` so the next caller retries; only a real response (including a genuinely empty one) is cached (`frontend/src/lib/data/templates.js:loadOrderTemplates()`).
- Diagnosis hint: "works in fresh automated runs, fails in a persistent browser tab even after clearing cache" points at in-memory module state surviving soft navigation.
- Invariant: a module-level "fetch once, cache forever" pattern must distinguish "fetch failed" from "fetch succeeded with nothing" — only the latter is a valid, cacheable answer.
  Full incident history: CLAUDE_HISTORY.md.


**Single arbitrated source per field (Pulse, 2026-10-20, commits `9a983ca5`, `8d6be90e`)** — When one
row shows fields that must move together (`ltp`, `close`, `change_pct`, `day_pnl`), exactly one
arbitrated primary source feeds each field. Any secondary channel (REST batch quote, raw broker OHLC,
a bespoke copy of the apply logic) is fallback-only.

| Field | Primary source | Fallback-only |
|---|---|---|
| Positions/Holdings `ltp` | SSE tick via `symbolStore` (`snap.ltp`) | REST batch quote (`liveQ.ltp`) |
| Day P&L % denominator (`_prev_market_value`) | Backend `prev_close`, accumulated per leg in `_prevCloseSsot` / `_prevCloseHoldSsot` ([`pulseUnified.js:455`](../../frontend/src/lib/data/pulseUnified.js#L455), [`:567`](../../frontend/src/lib/data/pulseUnified.js#L567)) | `\|avg × qty\|` cost basis when no leg has a prior settlement ([`finalizeRows`, `pulseUnified.js:836-840`](../../frontend/src/lib/data/pulseUnified.js#L836)) |
| Underlying-anchor row fields | `_applyQuoteFields(row, snap, q)` at [`pulseUnified.js:712`](../../frontend/src/lib/data/pulseUnified.js#L712) and [`:730`](../../frontend/src/lib/data/pulseUnified.js#L730), the same entry point real rows use | None. The bespoke `_applyUnderlyingQuoteFields` is deleted |

`row.close` stays live-quote-sourced for bid/ask/depth display and is deliberately not the Day P&L %
denominator. The left grid `change_pct` column is headed "Chg %" (raw symbol day change, no qty, live-quote-sourced);
the right-grid `day_pnl_pct` column is headed "Day %" (Day P&L ÷ previous value).

**Single arbitrated value per field, enforced in `symbolStore` — `ltp` staleness ratchet closed, `close` priority-ordered, `day_change`/`day_change_pct` store-derived (2026-12-08)** —
`symbolStore` exposes one value per field to every consumer, whichever publisher wrote last. Its write
path is one pure function, `computeSymbolMerge()`, so the decision the tests exercise is the shipped one.
- **Single decision point.** `computeSymbolMerge()` ([symbolStoreArbitration.js:269](../../frontend/src/lib/data/symbolStoreArbitration.js#L269))
  is called from `_mergeSymbolWrite()` ([symbolStore.svelte.js:324](../../frontend/src/lib/data/symbolStore.svelte.js#L324), call at
  [:332](../../frontend/src/lib/data/symbolStore.svelte.js#L332)). The store only applies the result (SvelteMap write, dirty-set,
  tickBus, persist scheduling).
- **`ltp` staleness ratchet closed.** The stored `ltp_ts` is gated through `effectiveStoredLtpTs()` ([symbolStoreArbitration.js:109](../../frontend/src/lib/data/symbolStoreArbitration.js#L109)).
  A REST write (`ltp_ts: 0`) is rejected by the plain `incomingTs < storedTs` compare ([:300](../../frontend/src/lib/data/symbolStoreArbitration.js#L300)), except when
  `isTimestampStale()` ([:182](../../frontend/src/lib/data/symbolStoreArbitration.js#L182)) says the stored WS stamp is older than `STALE_THRESHOLD_MS` (75s, [:168](../../frontend/src/lib/data/symbolStoreArbitration.js#L168),
  [:305](../../frontend/src/lib/data/symbolStoreArbitration.js#L305)). A fresh WS tick still wins over a REST write. The 75s value matches `TICK_STALE_MS` in
  [tickStaleness.svelte.js:52](../../frontend/src/lib/data/tickStaleness.svelte.js#L52); the two are pinned to the same literal by a test, not imported, because the tickStaleness module
  is a `$state` module with DOM and toast dependencies. A reclaimed `ltp` keeps the old WS stamp, so later REST writes stay accepted until a WS tick re-stamps it.
- **`close` is priority-ordered, not last-write-wins.** Each publisher tags its write with `closeSource`:
  `position`/`holding` (3) > `pulse`/`watch` (2) > `mover` (1) ([CLOSE_SOURCE_PRIORITY](../../frontend/src/lib/data/symbolStoreArbitration.js#L199),
  [closeSourcePriority](../../frontend/src/lib/data/symbolStoreArbitration.js#L211)). Tags are set at
  [marketDataStores.svelte.js:145](../../frontend/src/lib/data/marketDataStores.svelte.js#L145) (position),
  [:177](../../frontend/src/lib/data/marketDataStores.svelte.js#L177) (holding), [:224](../../frontend/src/lib/data/marketDataStores.svelte.js#L224) (watch),
  [:285](../../frontend/src/lib/data/marketDataStores.svelte.js#L285) (pulse), [:306](../../frontend/src/lib/data/marketDataStores.svelte.js#L306) (mover).
  `shouldAcceptCloseWrite()` ([symbolStoreArbitration.js:229](../../frontend/src/lib/data/symbolStoreArbitration.js#L229)) accepts a write only when its priority is `>=`
  the stored one ([:308-310](../../frontend/src/lib/data/symbolStoreArbitration.js#L308)).
  - **Session boundary, not a wall-clock window.** A stored `close` from before today's session boundary counts as unstamped, so the first write of the day always wins.
    The plan proposed a 45-75s window; it was rejected because `close` is constant for the whole session and a short window would flip the value whenever a slower poller
    missed its cadence (documented at [symbolStoreArbitration.js:49-57](../../frontend/src/lib/data/symbolStoreArbitration.js#L49)).
  - **`skipCloseSymbols` is kept, not removed.** [publishPulseQuotes()](../../frontend/src/lib/data/marketDataStores.svelte.js#L255) still accepts it (opt-in, [:245-271](../../frontend/src/lib/data/marketDataStores.svelte.js#L245)).
    The store-level rule now produces the same outcome on its own. Removing it is a consumer-facing change left for a later pass.
- **`day_change`/`day_change_pct` are never accepted from a publisher.** Both are absent from `NUMERIC_FIELDS` ([symbolStoreArbitration.js:128](../../frontend/src/lib/data/symbolStoreArbitration.js#L128)),
  so publisher values are dropped silently. `recomputeDayChange()` ([:247](../../frontend/src/lib/data/symbolStoreArbitration.js#L247)) is applied to the settled `ltp`/`close` pair
  on every write ([:345-352](../../frontend/src/lib/data/symbolStoreArbitration.js#L345)) and on cold hydration ([symbolStore.svelte.js:210-220](../../frontend/src/lib/data/symbolStore.svelte.js#L210)).
  Publishers still send these keys, which is harmless. The formula matches `underlyingQuoteUtils.js:buildUnderlyingQuoteUpdate`.
- **Known gaps, open.** `price_source`/`is_animating` are still dropped by the field allowlist, so the `_propagateStaleAndSource` path in `pulseUnified.js` is inert
  (rationale at [symbolStoreArbitration.js:137-154](../../frontend/src/lib/data/symbolStoreArbitration.js#L137)). `underlyingSpotStore.svelte.js` keeps its own `day_pct`/`prev_close` state
  and does not route through `symbolStore`. `portfolioStore`'s `_liveHoldingsValue` still samples `getSnapshot().ltp` independently. These belong to the consumer-migration pass.
- Invariant: a `symbolStore` consumer never reads a `day_change`/`day_change_pct` that was not derived from the `ltp`/`close` pair the store currently holds. A REST
  `ltp` is never permanently locked out by a dead WS feed. A lower-priority `close` source never overwrites a fresher higher-priority one within the same session.
- Tests: `frontend/src/lib/__tests__/data/symbolStoreArbitration.test.js` (interleaved property-style writes across all five publishers, the `ltp` staleness
  reclaim, the `close` priority gate, publisher-supplied `day_change` having zero effect); `symbolStoreCloseSourceActivation.test.js`; `symbolStoreMergeWiring.test.js`
  (the 75s literal pinned to `TICK_STALE_MS`); `frontend/e2e/payoff_chart_ltp_chg_consistency.spec.js` (Payoff LTP and Chg% never visibly disagree over a short window).


**`marketOpenStore` — one shared market-open poll (2026-11)** —
- `marketOpenStore` ([stores.js:1429-1435](../../frontend/src/lib/stores.js#L1429)) is one `readable` backed by
  `createMarketOpenPoll()` ([marketHours.js:412](../../frontend/src/lib/marketHours.js#L412)). It replaces four independent
  30s pollers, each calling `isNseOpen()`/`isMcxOpen()` and caching locally: `RefreshButton.svelte` ([:121](../../frontend/src/lib/RefreshButton.svelte#L121)),
  `PositionStrip.svelte` ([:360](../../frontend/src/lib/PositionStrip.svelte#L360)), `OrderTicket.svelte` ([:2584](../../frontend/src/lib/order/OrderTicket.svelte#L2584))
  and `SymbolPanel.svelte`'s Chain-tab resolution ([:2138](../../frontend/src/lib/SymbolPanel.svelte#L2138)).
- It is wired through `visibleInterval` ([stores.js:1426](../../frontend/src/lib/stores.js#L1426)), not a bare
  `setInterval`. Per the `stores.js` comment, that keeps pause-while-hidden, immediate refire on return and the
  hibernation subscriber. `visibleInterval` returns a teardown function, which `clearIntervalFn` invokes.
- Consolidation test: `frontend/src/lib/__tests__/marketOpenStoreConsolidation.test.js`.
- Other consumers on the same store (not separate timers): `quoteStream.js` gates its SSE stream
  through a `marketOpenStore` subscription ([quoteStream.js:304](../../frontend/src/lib/data/quoteStream.js#L297)),
  and `marketAwareInterval()` ([stores.js:530](../../frontend/src/lib/stores.js#L530)) fires its
  closed-to-open edge from a `marketOpenStore` subscription. Its main cadence is still its own
  `visibleInterval`, which no-ops outside market hours.
- **Edge latency.** The store recomputes on every 30s tick and whenever a `/api/market/status`
  fetch lands. The tick does not fetch status on every beat. It re-fetches only when the cached
  copy is older than 2 min or a session boundary has passed since it landed
  (`refreshMarketStatusIfStale()`, [marketHours.js](../../frontend/src/lib/marketHours.js),
  20s throttle, single-flight). The separate status poller runs every 5 min
  (`startMarketStatusPoller()`, [stores.js](../../frontend/src/lib/stores.js)). A session boundary
  therefore reaches every consumer within about one tick (~30s). A status change with no boundary
  waits for the next status fetch, at most about 2 min plus one tick. Consumers never run their
  own timer.

**`baselineGapDayPnlSubstitute` — OPEN RISK, needs an operator decision (2026-11-28)** —
- `baselineGapDayPnlSubstitute(p)` ([nav.js:119-121](../../frontend/src/lib/data/nav.js#L119)) returns the row's own
  lifetime `pnl` for a `baseline_stale` row. `baseDayPnlForPosition` returns it ([:160](../../frontend/src/lib/data/nav.js#L160)),
  so every aggregate built on it inherits the value. The backend mirror is `pnl_math.baseline_gap_day_pnl_substitute`.
  A hard 0 was rejected earlier, because it hid a real loss from `loss-positions-total`.
- **OPEN RISK — flagged, not approved.** The substitute shows a full LIFETIME P&L figure as Day P&L. It is only a fair
  proxy for today's move when prior-day gains are small. Per the 2026-11-28 audit, most display surfaces (NavStrip,
  derivatives Legs grid, PerformancePage, TOTAL rows) show this figure with no staleness marker. Only the MarketPulse
  Day P&L column renders "—" for `baseline_stale` rows ([pulseColumns.js:718](../../frontend/src/lib/data/pulseColumns.js#L718)).
- Needs an operator decision: keep lifetime P&L as the displayed Day P&L with a marker on every surface, render "—"
  as MarketPulse does, or choose another tradeoff. Do not treat the current behaviour as settled.

**CSS colour tokens — row stripe and amber alphas, consolidated (2026-11; commit `7e61fe64d`)** —
- `--grid-row-alt-bg` ([app.css:647](../../frontend/src/app.css#L647)) is the single canonical row-stripe token.
  `--row-tint-odd-bg` ([:656](../../frontend/src/app.css#L656)) and the ag-Grid `--ag-odd-row-background-color`
  ([:1643](../../frontend/src/app.css#L1643)) alias it. `--grid-row-alt-bg-strong` ([:655](../../frontend/src/app.css#L655)) is a
  deliberate α0.55 variant for pills, not drift.
- `--algo-amber-18`, `-22` and `-55` ([app.css:88-90](../../frontend/src/app.css#L88)) are pure aliases of existing amber
  tokens, so they resolve to the exact prior literal values. `--algo-amber-70`, `-85` and `-90` ([:91-93](../../frontend/src/app.css#L91))
  are new names for alphas that previously had no token. The 2026-11-28 audit reports no visible colour change.
- Use these tokens. Do not reintroduce the literal rgba values.

**Chain ITM wash spans the strike column; basket-leg pill contrast (2026-10-23; commit `a0e2e3e0`)**
— Cosmetic. The ITM call and put background wash stopped at the CE/PE cell boundary. It now extends
into the shared strike column: ITM calls spread right toward centre, ITM puts spread left toward
centre. The Chain-tab basket-leg pill in `SymbolPanel.svelte` moves from the faint rest-state alpha
(-14) to the existing -22 emphasis tier. No new colour is introduced.

**Chain ITM wash hue swapped — CE orange, PE green (2026-10-25, commit `14e64d68`)** — A deliberate operator reversal of the
2026-09-30 header-aligned wash: ITM calls wash `--algo-orange`, ITM puts wash `--algo-green`
(`.chain-row-itm-call .chain-td-ce`, `.chain-row-itm-put .chain-td-pe`, [OptionChainTab.svelte](../../frontend/src/lib/order/OptionChainTab.svelte)).
The ATM row marker is an inset `box-shadow`, not a border, and `.chain-row-active.chain-row-atm` carries both edges.
Do not revert the hue without a new explicit operator instruction.
Full history: CLAUDE_HISTORY.md.

**Mobile page header never wraps; footer top-aligns; status pills stay whole (2026-10-23)** — On the algo shell
([`+layout.svelte`](<../../frontend/src/routes/(algo)/+layout.svelte>)), `.page-header` is `flex-wrap: nowrap` ([+layout.svelte:2315](<../../frontend/src/routes/(algo)/+layout.svelte#L2315>))
so only `.ats-root` shrinks and scrolls; `.algo-footer` is `align-items: flex-start` at ≤640px ([+layout.svelte:2461](<../../frontend/src/routes/(algo)/+layout.svelte#L2461>));
`OrderCard`'s `.algo-status-pill` is `flex-shrink-0` ([OrderCard.svelte:229](../../frontend/src/lib/order/OrderCard.svelte#L229));
the status-chip row scrolls ([OrderBook.svelte:1104-1114](../../frontend/src/lib/OrderBook.svelte#L1104)).
Invariant: header overflow is absorbed by a shrinking child (AlgoTimestamp's scroll), never by wrapping the row. Button groups are always pinned and visible.
Full history: CLAUDE_HISTORY.md.


**Frontend SWR extension — Orders grid, LogPanel tabs and Derivatives strategy/spot survive reload (2026-11-19)** — Stale-while-revalidate for surfaces that blanked on reload, chosen by fetch shape. `ordersStore` ([marketDataStores.svelte.js:639](../../frontend/src/lib/data/marketDataStores.svelte.js#L639)) is a `createDataStore` singleton whose fetcher throws on a broker-leg failure; its "no data yet" gate is `value == null && !error && !meta.fetchFailed` ([OrderBook.svelte:122](../../frontend/src/lib/OrderBook.svelte#L122)), not `loading`. LogPanel tabs use `cachedRead`/`cachedWrite` ([persistentCache.js](../../frontend/src/lib/data/persistentCache.js)) per mode or scope; the mode-switch wipe effect needed a `_hydratedForMode` one-shot guard ([LogPanel.svelte:394](../../frontend/src/lib/LogPanel.svelte#L394)) so the hydrated mode's first run skips only the stale-rows clear, not its routing branches. The derivatives strategy cache and `underlyingSpotStore` Tier-2 persist per root; hydration runs in `loadUnderlyingSpots()` ([underlyingSpotStore.svelte.js:108](../../frontend/src/lib/data/underlyingSpotStore.svelte.js#L108)).
Invariant: a store read from inside a `$derived` stays a pure read. Tier-2 hydration, or any other `$state` write, belongs in the effect or onMount that calls it, never inside the read function.
Full history: CLAUDE_HISTORY.md.

**Frontend request-generation guard against out-of-order fetches (2026-09-28, commit aae9fd03)** — `createDataStore` in `frontend/src/lib/data/dataStore.svelte.js` now carries a generation/request-ID on every fetch and discards responses from older generations. A slower older fetch could previously clobber a faster newer one's result, leaving stale data displayed as current. Invariant: response consumer always rejects any payload with gen_id < current_gen_id before applying to store state.


**Paired and Exp Close views (issue 179)** — Both show open positions only, one row per position, with no order status, reason text, tags or St column. Rows sit under bucket headings (To close / Netted / OTM / Futures / Not known), assigned per pair group so a pair is never split; a stale, unknown-moneyness or outside-plan row is Not known, never OTM. C1.. marks each row that needs closing and N1.. every leg of a netted pair ([expiryBuckets.js](../../frontend/src/lib/data/expiryBuckets.js)). A column sort in Paired hides the headings. Each heading shows its row count and a short hint; the heading label and each C/N label open an explanation on click (C/N include the plan's reason, which is shown nowhere else). Pairing and numbers come from the server close plan (`planToBandRows` / `planToPairedRows`, [expiryClosePlan.js](../../frontend/src/lib/data/expiryClosePlan.js)), per account; a netting pair stays contiguous (future last) and shares one left tint.
- `Covered` / `To close` are lots. A leg the plan does not cover, has unknown moneyness, or is re-planning (it or a pair partner changed) shows "—", never 0.
- A row click in either view closes the to-close quantity, else (0 or "—") the whole position.
- Paired excludes drafts, closed rows and equity holdings; in sim mode it takes nothing from the (live) plan. Test: `frontend/e2e/derivatives_exp_pairs.spec.js`.

**Position state badge system (2026-10-16)** — `positionStateBadge(row)` ([positionStateBadge.js](../../frontend/src/lib/data/positionStateBadge.js)) is the St-column SSOT on MarketPulse Positions (no derivatives Legs view has a St column, issue 179); priority is auto-paired > orphan. The Legs data pipeline (`expiryPnl.js:buildPositionRowFromBroker()`) must pass `has_gtt`, `pair_group_key` and `is_orphan` through, since a field whitelist once blanked the glyph. `pairGroupSort.js` keys on `${account}|${pair_group_key}`. The two auto-pairing algorithms (`_auto_pair_positions` vs `_classify_mcx_group`) are separate decisions.
Invariant, still in force for chase: it does not consult `pair_group_key` for any execution decision. `AlgoOrder.parent_order_id` remains the only order-level pairing signal execution paths read.
Full history (includes the removed manual-pin feature): CLAUDE_HISTORY.md.

**Draft positions — long-press selection, OrderBook/LogPanel relabel, per-underlying payoff toggle (2026-10-21)** — Draft
rows behave as real positions except for margin, chase, and close (the "bracket" exclusion named in the original 2026-10-21 fix and in PULSE_SPEC.md §4.4.1 is stale — the Bracket feature no longer exists as of the T3.1 removal, flagged not fixed in the spec). Bulk clear is entered from a draft row's long-press or
right-click gesture (`longPress.js`); drafts show a `DRAFT` pill in OrderBook and LogPanel
(`isDraftOrderRow()`, [draftOrderRow.js](../../frontend/src/lib/data/draftOrderRow.js)). The per-underlying `DRAFT ON` / `DRAFT OFF` payoff toggle is gated in one
place: `_isLegEnabled` calls `isDraftLegIncluded()` ([derivativesMath.js](../../frontend/src/lib/data/derivativesMath.js)). Spec: [PULSE_SPEC.md](../../docs/specs/PULSE_SPEC.md) §4.4.1.
Invariant: a draft row is never counted in an order-status chip. The payoff toggle narrows only `source === 'draft'` legs, and only through `_isLegEnabled`. It never hides the Legs or Positions grid row, so Clear stays reachable regardless of toggle state.
Full history: CLAUDE_HISTORY.md.

**Draft sweep at market open, and the unified draft gesture (2026-10-22)** — `_sweep_stale_drafts()` ([background.py](../../backend/api/background.py)) auto-clears a draft that survives past the next trading-day 08:00 IST boundary, through the same guard the Clear button uses (`orders.py:_draft_delete_by_id`). Draft gestures open the unified [SymbolContextMenu.svelte](../../frontend/src/lib/SymbolContextMenu.svelte); "Select for clear" is the only path into selection mode.
Invariant: a draft row's gesture opens the one unified menu, like every other row. Selection for clear is reached only through that menu's item, never through a bare gesture.
Full history: CLAUDE_HISTORY.md.

**Auto-pairing is CE/PE-aware, and the Positions grid is per-account (2026-10-17)** — The lot-waterfall key is
`(account, root_symbol, option_type)` in `_auto_pair_positions()` ([positions.py](../../backend/api/routes/positions.py)) and
`splitPairedLots()` ([lotPairSplit.js](../../frontend/src/lib/data/lotPairSplit.js)). `option_type` comes from a digit-anchored regex
(`_option_type()` / `_optTypeFallback()`), so equity tickers ending in CE or PE are never read as options. MarketPulse keys rows by
`(account, symbol)` via `mergePositionRows()` ([pulseUnified.js](../../frontend/src/lib/data/pulseUnified.js)). Spec: [PULSE_SPEC.md](../../docs/specs/PULSE_SPEC.md) §14.
Full history: CLAUDE_HISTORY.md.

**Underlying-block-order preservation in grid sort composition (2026-10-17)** — MarketPulse (`_pairGroupPostSort`) and
PerformancePage ([perf/+page.svelte](../../frontend/src/routes/(algo)/admin/perf/+page.svelte)) compute underlying-block anchors first and apply the account/pair sort only within each block; `pairGroupSort.js` orphans are account-scoped.
Invariant: never let an account/pair sort run before a block-anchor computation reads the result — composition order is critical to preserve cross-option grouping.
Full history: CLAUDE_HISTORY.md.

**Hand-rolled-grid column sort SSOT — `columnSort.js` / `columnSort.svelte.js` (2026-11)** — `cycleSortState` and
`applyColumnSort` ([columnSort.js](../../frontend/src/lib/data/columnSort.js)) are the reusable sort SSOT for any hand-rolled grid, sharing ag-Grid's `SORT_CYCLE` (`algoGridUtils.js`). On the derivatives Legs grid the column sort replaces the pair-group call at the same structural point inside `composeDisplayedCandidates()` ([candidateRowComposition.js](../../frontend/src/lib/data/candidateRowComposition.js)), and the drafts-last reshuffle still runs after it. Leg accessors read the same pure helpers as the rendered cells (`derivativesMath.js` `legLiveLtp` / `legChgPct` / `legCost`; `lotsForRow.js` `legLotsValue`). Checkbox, Covered, To close and EV columns are unsortable; Exp Close headers are inert.
Invariant: an account/pair-group sort composition's "no explicit sort" path must stay byte-identical to its pre-column-sort behaviour; a new explicit sort mode only ever REPLACES the default clustering call at the same structural point, never wraps or reorders around it.
Full history: CLAUDE_HISTORY.md.

**Derivatives Legs view is a three-mode dropdown (2026-11-18, commit `efe3dd67`)** — Legs (the default: grouped by account, no pairing), Paired (grouped by the server plan's netting pairs, issue 179) and Exp Close. Legs uses `sortRowsByAccountOnly()` ([pairGroupSort.js:199](../../frontend/src/lib/data/pairGroupSort.js#L199)), selected inside `composeDisplayedCandidates()` ([candidateRowComposition.js:49](../../frontend/src/lib/data/candidateRowComposition.js#L49)). The underlying-anchor row guard tests `legsTab === 'expiry'`.
Invariant: each mode's no-explicit-sort path is a pure grouping choice. An active column sort still overrides it at the same structural point.
Full history: CLAUDE_HISTORY.md.

**Derivatives Legs grid tracks; Greeks and Risk as CSS grids** — No view has a St column (issue 179). One `.cand-grid`
track list serves all views; `.cand-grid-pairs` (Paired, Exp Close) fills the `--cand-plan-tracks` slot with the two plan
columns.
Greeks (`.opt-kv-greeks`, [`+page.svelte:7105`](<../../frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7105>)) and Risk (`.opt-kv-risk`,
[`+page.svelte:7170`](<../../frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7170>), `.kv-pair` `display: contents` at [`:7199`](<../../frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L7199>)) are CSS grids. Test: `derivatives_legs_paired_expclose_dropdown.spec.js` (track count).
Invariant: a `.cand-grid` row-type template must emit exactly one DOM child per grid track. Adding or
removing a column requires updating every row type's markup and its matching
`grid-template-columns` block in lockstep. A guard added to one row type alone silently mis-aligns the
grid.
**Derivatives Legs grid — trader-flow column order + decision columns (2026-12-20)** — columns read in a trader's flow, pinned
St · Symbol · Acct first: size & entry (Qty · Lots · O/N Qty · Avg) | where it is now (LTP · Chg % · P.Close · Model) | how it is
doing (Day P&L · P&L · P&L % · Exp P&L · Capt %) | time & risk (Extrinsic · **Close cost · Θ yield · Dist σ** · IV · Δ · Γ · Θ · 𝒱 · EV).
All four row types (header, `CandidateLegRow`, anchor, TOTAL) and both track templates follow this order; Pulse is unchanged.
The three decision columns come from [`legsDecisionColumns.js`](../../frontend/src/lib/data/legsDecisionColumns.js) (pure, null-safe,
null renders `—`, never 0): Close cost = `-ltp × qty` in the same contracts basis the P&L cell uses (debit-positive: + buy back a
short, − proceeds from a long; TOTAL is `—` if any enabled leg has no price); Θ yield = per-unit daily θ / LTP × side sign (+ earning,
− costing; options only; the Θ yield header carries an InfoHint); Dist σ = |S−K| / (S·IV·√(DTE/365)) with the per-leg expiry from the
instruments master (% distance and ITM/OTM in the cell tooltip). Sort accessors come from the same module (`legsDecisionSortSpecs`).
Visibility: the 3 cells carry `.cand-wide-col` and the 3 tracks are the `--cand-dec-tracks` custom property, defined only at
`@media (min-width: 1180px)` — below it the cells are `display:none` and the tracks vanish, so mobile never grows horizontally
(DOM still has 26 children per row, rendered children always equal the track count). Not shipped: per-leg POP (the API only returns the
strategy-level `risk.pop`) and return-on-margin (no per-leg margin field). Tests: `legsDecisionColumns.test.js`,
`derivatives_legs_trader_column_order.spec.js`.

Full history: CLAUDE_HISTORY.md.

**Derivatives Legs dropdown narrowed; Greeks header decoration; Risk & EV responsive (2026-11-19)** — `.cand-view-select`
is narrower. Greeks headers take the `--grid-header-*` decoration, scoped to `.opt-kv-greeks`. Risk & EV is a 4-track grid
below 1180px and a 6-track grid above it, with a six-cell header row; the `.kv-pair` markup is unchanged.
Invariant: the Risk & EV header's visible cell count and the grid's actual track count are driven by the identical `@media (min-width: 1180px)` query, so they can never disagree.
Tests: `frontend/e2e/derivatives_greeks_risk_restructure.spec.js`, `frontend/e2e/alignment_overflow_audit.spec.js`.
Full history: CLAUDE_HISTORY.md.


**6D-audit fix batch — payoff-clip, pnl-sync, auth-gating (2026-12-02)** — Five fixes shipped from a full-codebase `/6d-audit` pass, alongside the theoretical-Day-P&L redesign above.
- **Payoff-clip spot anchor, tz-sort crash, account-scope leak** (`backend/api/algo/payoff_clip.py`, `routes/derivatives.py`). The multi-account payoff-clip video generator (`129591390`) had: (1) a last-write-wins spot anchor across accounts' FUT legs (now resolved via the shared `resolve_mcx_option_underlying_future`, with a deterministic front-month tie-break fallback); (2) a guaranteed `TypeError` sorting mixed tz-naive/tz-aware timestamps whenever both tradebook-event and AlgoOrder-fill data existed for the same day (now normalized via `_coerce_aware_ist()`, which interprets a naive datetime as IST wall-clock, never UTC); (3) an account-scope leak via masked-account collisions — `BrokerPnlHistory.account` filtering by a masked string is only safe for a REGISTERED account (`utils.is_account_registered()`, new), since an unregistered account's mask isn't provably unique. `_resolve_accounts_scope()`'s sibling bug (a masked-form collision resolving to "whichever roster entry iterates first") now fails the whole request closed (403) rather than guessing.
- **PNL-sync incremental marker + Dhan off-by-one** (`scripts/dhan_pnl_sync.py`, `scripts/kite_console_pnl_sync.py`). Both scripts run as fresh subprocesses and never called `reload_cache()`, so a marker written by a previous day's run was invisible — Dhan re-pulled its entire history from 2026-04-01 every day, and Kite's real browser login ran daily instead of only after an expiry. Fixed: both call `reload_cache()` before reading the marker. Separately, Dhan marked "synced through today" before that day's trades happened, permanently skipping them — now marks through `end - 1 day`.
- **Trader-scope leak of firm-wide theoretical P&L** (`backend/api/routes/positions_helpers.py:_apply_trader_scope`) — nulled out (the old firm-wide aggregate field is unscoped by nature; the NEW per-row field above needs no separate masking, since an out-of-scope account's rows are already filtered before this point).
- **PageRecorder + Payoff download button — visible-but-disabled for unauthenticated, not hidden** (operator decision). `GridDownloadButton.svelte` gained an additive `disabled` prop; visibility is now `onClick != null || disabled`, so a logged-out/demo-mode visitor sees a greyed control with a "Sign in to ..." tooltip instead of nothing. Threaded through `CardControls`/`CardHeader` as `downloadDisabled`. `PageRecorder.svelte` gained its own `authStore` subscription (same pattern as `NavCard.svelte`'s `isLoggedIn`). On a desktop/laptop browser narrowed below 640px, the record button is icon-only (text labels hidden via CSS), never fully hidden. Safari/macOS: `pageRecorder.js:_displayErrorMessage()` gained a `NotFoundError` branch hinting at System Settings → Privacy & Security → Screen Recording (not Safari-specific — reacts to the real error shape).
- **Correction (2026-12-03): the control IS fully hidden on real mobile phones, by design — the "never fully hidden" line above only holds for a narrowed desktop window.** `PageRecorder.svelte` wraps the whole control in `{#if browser && isRecordingSupported(navigator, window)}` with no `{:else}` (see the header comment there). `isRecordingSupported()` (`pageRecorder.js`) requires `navigator.mediaDevices.getDisplayMedia`, which iOS Safari and Android Chrome/WebView do not expose to web pages at all — confirmed a hard OS/browser platform limitation (same restriction Zoom's own web SDK hits; their mobile apps use iOS ReplayKit / Android MediaProjection, both native-app-only APIs unavailable to a website). No web-app code change can add real screen capture on a phone. Operator decision (2026-12-03): accept the limitation — mobile stays recording-unavailable, confirmed by `e2e/page_recorder_control.spec.js`'s existing "hidden entirely when getDisplayMedia is unsupported" assertion.
- **NavCardBreakdown reopen-freeze + derivatives grid regressions.** `NavCardBreakdown.svelte`'s row-update `$effect` read `rows`/`total` only AFTER an early-return guard — any run where the guard tripped (every time the popup closes) left the effect with zero tracked dependencies, so it never ran again for the rest of the session; fixed by reading both values unconditionally before the guard. `.cand-grid`'s numeric columns (`12d059824`) now use `minmax(max-content, 1fr)` instead of a bare px floor, matching `.byund-grid`'s own convention. `CandidateLegRow.svelte`'s closed-row opacity (`27f88c31c`) no longer dims the sticky pinned cells, which reopened the 2026-11-28 pinned-column bleed-through fix.
- Invariant (payoff-clip): a masked account string is only safe as a filter key when it is provably unique — i.e., the account is registered via `register_accounts()`. An unregistered account's mask must never be used to scope a query against another table.
  Tests: `test_payoff_clip.py` (44→54), `test_dhan_pnl_sync.py`, `test_kite_console_pnl_sync.py`, `test_positions_helpers.py`, `page_recorder_payoff_auth_gating.spec.js`, `nav_card_breakdown_popup.spec.js`, `derivatives_legs_snapshot_scroll_width_consistency.spec.js`.

**Payoff-clip chart parity with the live Payoff chart — legend, breakeven markers, single-transition-leg overlay, colour fix (2026-12-03)** — Six additive items bringing each rendered frame closer to `OptionsPayoff.svelte`, scoped by the operator to explicitly EXCLUDE any "today curve" / historical-implied-vol work (still a separate, deferred design decision — the module's own "No fabricated historical volatility" design principle is untouched).
- **Legend.** `_build_frame_figure()` now draws a legend; the expiry curve carries `label="Exp P&L"` — the exact text the live chart's own legend uses for that curve. A "Breakeven"/"Spot" entry appears only when that marker is actually drawn for the frame (mirrors the live chart's own rule that the legend never advertises a marker it isn't showing).
- **Breakeven markers.** `_compute_breakevens(curve)` ([payoff_clip.py](../../backend/api/algo/payoff_clip.py)) is a pure function mirroring `OptionsPayoff.svelte`'s `adjustedBreakevens` derivation exactly — linear interpolation between the two curve points bracketing a zero-crossing, never snapped to the nearest grid point, with exact-zero-grid-point duplicates deduped. Drawn amber (`#fbbf24`) dashed with a ₹-labelled price, same literal colours the live chart uses for its own breakeven vertical.
- **Position overlay shows only the ONE leg that caused each frame — never the full held book.** Corrected mid-build from an initial "show every held leg" misreading: each transition frame exists because of one real trade/settlement/devolvement on one symbol, so the overlay must show just that leg. `TimelineFrame` gained `changed_legs: list[dict]` ([payoff_clip.py](../../backend/api/algo/payoff_clip.py)), populated by diffing consecutive snapshots via `_changed_leg_keys()` — the same per-key test `_legs_changed()` already used, now returning every changed key instead of collapsing to a bool. Computed at both `_build_history_frames()`'s per-day loop and `reconstruct_position_timeline()`'s "today" extension step. Always `[]` for the 'seed' frame (a starting snapshot, not a transition). `render_frame_curve(legs, changed_legs=...)` masks `changed_legs` via `_build_transition_rows()` (account masked via `mask_account()` before anything reaches `_build_frame_figure()`) into a `transition_legs` payload key, defensively capped at `MAX_TRANSITION_LEGS=4` with a "+N more" row for the rare multi-symbol-same-day case — the curve itself is UNAFFECTED, always built from the frame's full `legs` (the combined book), never narrowed to just what changed. Drawn as plain `fig.text()` lines in a fixed bottom band (`_OVERLAY_BAND`, sized for the worst case so the plot area never jitters frame-to-frame), not an `ax.table()`.
- **Zero-P&L line** — re-verified, now the live chart's own literal `rgba(255,255,255,0.25)` solid (was an approximated grey dashed).
- **Colour/style polish** — pulled from `OptionsPayoff.svelte`'s own literals, never guessed: expiry curve `#7dd3fc` dashed (was `#38bdf8` solid), muted axis labels `#7e97b8`.
- **Spot marker — real fix, not just polish.** Changed from amber dotted to cyan `#22d3ee` solid, matching the live chart's own spot line exactly. The old amber/dotted spot marker was the SAME colour as the breakeven marker — the two were visually indistinguishable on a rendered frame.
- Invariant: the payoff-clip's position overlay shows exactly the leg(s) that caused a given frame's transition, never the full currently-held book; the payoff curve itself always reflects the full combined book regardless. `changed_legs`/`transition_legs` masking follows the same `mask_account()`-before-render guarantee the rest of this module already gives every other account-bearing value.
  Tests: `test_payoff_clip.py` (54→82): `TestChangedLegsTransitionDiff`, `TestComputeBreakevens`, `TestBuildTransitionRows`, `TestRenderFrameCurveTransitionWiring`, `TestFrameFigureLegendAndMarkers`, `TestTransitionOverlayRendering`.


**Payoff chart Holdings and Draft toggles relocated to the canvas's top-right corner (2026-12-06; iteration 3)** —
Holdings (`.legend-toggle`) moved out of the bottom `.payoff-legend` row. Draft (`.payoff-draft-toggle`) moved out of the derivatives CardHeader `right()` snippet. Both now render inside a `.payoff-toggle-stack` ([OptionsPayoff.svelte:1357](../../frontend/src/lib/OptionsPayoff.svelte#L1357), CSS at [:2753](../../frontend/src/lib/OptionsPayoff.svelte#L2753)). The stack is absolutely positioned `top: 0.5rem; right: 0.6rem` inside `.payoff-svg-stack`, mirroring the top-left `.payoff-stats` overlay. Holdings sits on row one and Draft on row two.
- Gating, click handlers and `draftToggleTitle` are unchanged. Props still come from `+page.svelte` ([derivatives/+page.svelte:6195](<../../frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L6195>)).
- The conditional `.payoff-reset` zoom pill moved from its old `right: 2.3rem` reservation to `top: 3.4rem; right: 0.6rem`, so it sits beneath the stack ([OptionsPayoff.svelte:2653](../../frontend/src/lib/OptionsPayoff.svelte#L2653)).
- Invariant: the two toggles render only in the canvas corner. The bottom legend keeps its Today, Day, Exp P&L, Breakeven and Spot chips, and no toggle overlaps the zoom pill.
- Tests: `frontend/e2e/derivatives_payoff_toggle_relocation.spec.js`.

**Payoff chart Exp P&L basis (C1, 2026-09)** — The Exp P&L value shown on the Payoff chart next to the expiry marker is priced at `payoffSpot` (anchor-contract basis), not `liveSpot`, so the number and the marker agree. The Legs-grid TOTAL row keeps reading `liveSpot` (`_legsExpPnlTotal`) by design. NSE underlyings tick live via the Tier-1b fallback. **Future work MUST NOT revert this to liveSpot** — the visual disagreement between marker and number (if it were to happen) is a user-facing defect. Invariant: chart value = marker position visually, always. Full history: CLAUDE_HISTORY.md.

**Dart-vs-number second computation, fixed (2026-10-23).** A local per-leg Exp P&L sum (`_chartExpPnlAtSpot`) diverged from the backend curve for multi-month MCX baskets, calendar spreads and futures legs, and is deleted. `OptionsPayoff.svelte` now renders `fmtMoney(curveAtSpot.expiry_value)`, the same value that draws the dart. Test: `frontend/e2e/derivatives_payoff_dart_number_parity.spec.js`. Chart value = marker position, always, now enforced structurally (one value, one reader). Full history: CLAUDE_HISTORY.md.

**Curve offsets use the curve's leg set (#167)** — `_expiryPnlOffset` iterates `candidatePositions` (the set the backend curve and `chartPnlOffset` are built from), not `_legsTotalsBase`, which follows the Legs view: Exp Close holds only expiring plan legs. Invariant (operator rule): the Legs view (Legs, Paired, Exp Close) and its search box have no effect on anything the payoff chart shows; only the grid and its TOTAL row follow them. No chart input may read `legsTab`, `_legsTotalsBase`, `displayedCandidates`, `expiryCloseAnalysis` or `_filterLegs`. Test: `frontend/e2e/derivatives_exp_pnl_tab_offset.spec.js`.

**Exp P&L session-boundary fix (2026-09-27, commit 8b47be7b)** — `isExpiredHeldContract()` in [expiryPnl.js](../../frontend/src/lib/data/expiryPnl.js) compares a held F&O leg's expiry against `tradingSessionDateIST()` (08:00 IST boundary), not `todayIST()`, so every Exp P&L consumer stays theoretical mark-to-spot through the overnight window.
Invariant: Exp P&L session boundary is always derived from the trading-session-date convention, matching `_SESSION_ANCHOR_CUTOFF_TS_SQL` and the Day P&L / nav rules elsewhere in CLAUDE.md. Full history: CLAUDE_HISTORY.md.

**Derivatives frontend parity (2026-10-23; commits `79c0ca77`, `7111bbe1`, `33b66acf`).** Three views that disagreed with the backend rule were aligned: expired-leg checks in [pageLoad.js](../../frontend/src/lib/derivatives/pageLoad.js) use `tradingSessionDateIST()` (08:00 boundary); `rollupByUnderlying` and `perRootReduce` in [derivativesMath.js](../../frontend/src/lib/data/derivativesMath.js) use `isFOSymbol()`, so equity tickers ending in CE or PE are not read as options; and TDAY-at-spot anchors to the backend curve via `resolveAnchorPollSpot()` ([pageLoad.js:251](../../frontend/src/lib/derivatives/pageLoad.js#L251)), keyed on contract month. Full history: CLAUDE_HISTORY.md.
- Invariant: the derivatives views agree on one session boundary, one F&O classifier, and one anchor contract.


**Navbar currency selector — INR default, USD switchable; scoped MVP (2026-12-09)** — A navbar
dropdown in the `(algo)` route group converts money figures on the highest-visibility surfaces.
It is display-only: no trading, sizing, alert or order path reads a converted value.
- **Rate source.** `get_fx_rates()` ([fx_rates.py:273](../../backend/shared/helpers/fx_rates.py#L273))
  fetches `https://api.exchangerate-api.com/v4/latest/INR`. The table is INR-based, so converting
  FROM INR MULTIPLIES by the rate (`rates.USD = 0.0108` means 1 INR = 0.0108 USD).
- **Cache, three steps.** (1) In-process, 24 h (`_TTL_FRESH`, [fx_rates.py:85](../../backend/shared/helpers/fx_rates.py#L85)).
  (2) A DB row, settings key `fx_rates.cache` ([fx_rates.py:89](../../backend/shared/helpers/fx_rates.py#L89)),
  written on each successful fetch and read when a cold fetch fails. (3) A cold or failed fetch falls
  back to a cache younger than 7 days (`_TTL_STALE_MAX`, [fx_rates.py:86](../../backend/shared/helpers/fx_rates.py#L86)).
  Older, or no cache at all: `rates: null`, `stale: true`. A rate is never fabricated.
  An `asyncio.Lock` de-dupes concurrent cold fetches. A failed fetch opens a 10-minute retry-after
  window (`_RETRY_AFTER_FAILURE`, [fx_rates.py:87](../../backend/shared/helpers/fx_rates.py#L87)), so an outage
  does not make every call pay the full timeout.
- **Settings-prefix fix.** `fx_rates.cache` is not a seeded operator setting. Without an exemption,
  `_prune_retired_keys()` deletes it on every restart. It is listed in `_OWNED_OUTSIDE_SEEDS_PREFIXES`
  ([settings.py:841](../../backend/shared/helpers/settings.py#L841), comment at [:858](../../backend/shared/helpers/settings.py#L858)).
  Any non-seeded settings key that code writes must be added there too.
- **Route.** `GET /api/meta/fx-rates` (`MetaController`, [meta.py:26](../../backend/api/routes/meta.py#L26))
  returns `{base: "INR", rates, as_of, stale}`. It is public, with no auth; this app has no global
  auth middleware, the same precedent as the public firm-NAV route. It always returns HTTP 200.
  Unavailability is `rates: null, stale: true`, never a 500.
- **Frontend store.** `currencyStore` ([currencyStore.svelte.js:157](../../frontend/src/lib/data/currencyStore.svelte.js#L157),
  factory at [:66](../../frontend/src/lib/data/currencyStore.svelte.js#L66), `setRegion` (renamed 2026-12-14 from `setCountry`), [currencyStore.svelte.js:146](../../frontend/src/lib/data/currencyStore.svelte.js#L146))
  is a Svelte 5 runes singleton shaped like `chartStore.svelte.js`. It persists `region` (default
  `"IN"`; the localStorage key text `rbq.cache.currency-country.v1` is deliberately unchanged), loads rates once via `currencyStore.init()` ([+layout.svelte:1136](<../../frontend/src/routes/(algo)/+layout.svelte#L1136>)),
  and refreshes every 24 h through `visibleInterval` (pause-while-hidden, [:152](../../frontend/src/lib/data/currencyStore.svelte.js#L152)).
  It exposes `version`, which bumps on a region switch.
- **Pure logic split out of the store.** `CURRENCY_REGIONS` (renamed 2026-12-14 from `COUNTRY_CURRENCY`; [currencyMath.js:75](../../frontend/src/lib/data/currencyMath.js#L75), keys IN/US/GB/EU/AE)
  and `convertFromInrPure` ([:81](../../frontend/src/lib/data/currencyMath.js#L81)) live in `currencyMath.js`,
  not the runes file. The Vitest config has no Svelte-runes compiler plugin, so a `.svelte.js` file
  cannot be unit-tested directly. Future `.svelte.js` stores that need unit tests should follow this
  split: pure logic in a plain `.js`, with a thin runes wrapper.
- **Formatters, kept out of `format.js`.** `moneyFmt` ([moneyFmt.js:51](../../frontend/src/lib/data/moneyFmt.js#L51)),
  `moneyCompact` ([:73](../../frontend/src/lib/data/moneyFmt.js#L73)) and `moneyFmtGrid` ([:99](../../frontend/src/lib/data/moneyFmt.js#L99))
  wrap the existing `aggFmt`/`aggCompact` rules on the converted magnitude. They reuse those rules,
  not reimplement them. `format.js` is untouched on purpose: its `aggCompact` and `pctFmt` also format
  Volume, OI and percentages, which must never convert. A null or unresolvable rate renders the raw
  ₹ value with a trailing `*` marker.
- **Deliberate visible change: symbols always show.** Migrated money cells now show a currency symbol
  even in the default INR state. Before this, they showed bare numbers. This is intentional, since a
  selector is pointless if the unit is ambiguous, but every operator sees it on first load.
- **ag-Grid refresh.** `valueFormatter` does not re-run when the store changes. Migrated grids refresh
  through an `$effect` on `currencyStore.version` that calls `refreshCells({force: true})`
  ([PerformancePage.svelte:254](../../frontend/src/lib/PerformancePage.svelte#L254), [:259](../../frontend/src/lib/PerformancePage.svelte#L259) (the effect body is `untrack()`-wrapped since 2026-12-14, so `currencyStore.version` is its only tracked dependency; see the 2026-12-14 money-SSOT entry below)).
  `MarketPulse.svelte` aliases `moneyFmtGrid` as `aggFmtGrid` ([:99](../../frontend/src/lib/MarketPulse.svelte#L99)).
- **MVP migration scope.** NavStrip P/M/H pills (`PositionStrip.svelte`, [:11](../../frontend/src/lib/PositionStrip.svelte#L11),
  [:742-756](../../frontend/src/lib/PositionStrip.svelte#L742)). MarketPulse Positions and Holdings grid money
  columns: `mkRightColDefs`, `mkPosSummaryCols`, `mkHoldSummaryCols`, `mkThetaCol` and the money
  columns of `mkFundsCols`. PerformancePage money columns.
  Deliberately NOT migrated, even in those files: `mkExpPnlCol`, `mkExtrinsicCol` and `mkCaptPctCol`
  in `pulseColumns.js` (each hardcodes its own `aggCompact`), and every Volume/OI column. Percentage
  columns are unchanged by design.
- **Deferred, still ₹ regardless of the selector.** `OptionsPayoff.svelte` local `fmtMoney`/`fmtSpot`;
  `NavBreakdown.svelte`; order-ticket surfaces; the six duplicate `_fmtInr` functions (`NavTab.svelte`,
  both `strategies` route files, `admin/history`, investor portal); chart tooltips (`EquityCurve.svelte`,
  `MultiPriceChart.svelte`); the inline `₹` literal in `LogPanel.svelte`; `derivativesMath.js` OTM-distance
  strings; and the three `pulseColumns.js` columns above. This list is the backlog for the next round.
- **Permanent limitation (operator-accepted).** Every backend-generated string (alerts, logs, activity
  lines, AI commentary; about 422 occurrences) bakes in ₹ at generation time. No frontend toggle reaches
  them. The public site and the investor portal have no shared layout with the `(algo)` navbar, so they
  get neither the selector nor the conversion.
  Pointers: desktop trigger [+layout.svelte:1522](<../../frontend/src/routes/(algo)/+layout.svelte#L1522>),
  mobile trigger [:1677](<../../frontend/src/routes/(algo)/+layout.svelte#L1677>), selectable list driven by
  `_selectableCurrencyRegions()` ([+layout.svelte:588](<../../frontend/src/routes/(algo)/+layout.svelte#L588>), which returns `Object.keys(CURRENCY_REGIONS)`; the trigger line numbers above predate later edits).
  Tests: `backend/tests/test_fx_rates.py` (24), `frontend/src/lib/__tests__/data/currencyStore.test.js`
  (24), `frontend/src/lib/__tests__/data/moneyFmt.test.js` (24), and
  `frontend/e2e/navbar_currency_selector.spec.js` (12 cases × 3 viewports: Volume/OI guard, percentage
  columns byte-identical across a switch, round-trip restores exact values).
- Invariant: a currency switch never changes a non-money value (Volume, OI, percentage) or a
  backend-generated string. A missing rate shows ₹ with a `*` marker, never a fabricated converted
  number. A stale rate is served only within 7 days, and is always marked `stale`.


**Dismissible overlay layout and keyboard handling (2026-10-17, commits b1d5979d + 92d29cbe).** `PositionStrip.svelte`'s NavBreakdown popup keeps its header outside the scrolling body (`.ps-bd-body`) and registers Escape through the shared `layerStack.js` coordinator. Invariant: (a) any dismissible overlay must keep its header/close-button OUTSIDE any element with `overflow-y: auto` (scrollbar gutter shrinks shared flex siblings), and (b) any dismissible overlay must register Escape via the shared `layerStack.js` coordinator via `pushLayer()/popLayer()`, never a raw per-element `onkeydown` on a non-focusable element. Full history: CLAUDE_HISTORY.md.


**Payoff chart spot — three-state loading/error/unavailable display, value/label mismatch fixed, staleness badge (2026-12-14; commit `068098f9f`)** —
- **Before.** An unresolved spot rendered as a silent blank, indistinguishable from genuinely no data. The
  chart could also show a front-month batch price under an anchor-contract's label, and had no staleness
  indicator.
- **Fix.** `OptionsPayoff.svelte` now shows three mutually exclusive states, each with its own marker:
  `loading` (a fetch is in flight for the current underlying), `error` (the strategy fetch failed, `_stratFails > 0`),
  and `unavailable` (a successful fetch returned no spot). The price shown is the one for the anchor contract
  the label names. A staleness badge reuses the existing 75s `TICK_STALE_MS` convention
  ([tickStaleness.svelte.js:52](../../frontend/src/lib/data/tickStaleness.svelte.js#L52)).
- Invariant: the Payoff chart never shows a blank for an unresolved spot without saying whether it is loading,
  in error, or unavailable. A price is never shown under a label that names a different contract.
- Tests: `frontend/e2e/derivatives_payoff_spot_three_state.spec.js`,
  `frontend/e2e/derivatives_payoff_spot_stale_tick.spec.js`.


**Frontend money-value SSOT consolidation; currency-switch refresh no longer runs on every live tick (2026-12-14; commit `8c6c75579`)** —
Confirmed divergences between formulas that claimed to agree. Each now reads one shared store value:
- holdings Day P&L; the option-premium classifier, which was not digit-anchored, so an equity ticker ending in
  "PE" (PRINCEPIPE) was counted as option premium; holdings market value, which had three different fallback
  chains; holdings lifetime P&L, split between live-tick and poll-raw values; positions TOTAL Day %, which used
  three different denominators; the dashboard Day % denominator; three copies of the live-cash fallback rule;
  and a `utilPct` display bug that rendered 42% as 0.42%.
- **Currency-switch perf regression.** The `$effect` in [PerformancePage.svelte:240-259](../../frontend/src/lib/PerformancePage.svelte#L240)
  force-refreshed every grid column on every live tick. The refresh calls are now `untrack()`-wrapped, so
  `currencyStore.version` is the only tracked dependency and cells refresh only on a currency change.
- **Payoff chart Day Model P&L chip.** Added to [OptionsPayoff.svelte](../../frontend/src/lib/OptionsPayoff.svelte)
  (`dayModelPnl` hint, ~line 1445), matching NavStrip's Day Model P&L pill.
- Invariant: every money figure reads one shared store value per concept. A currency switch refreshes grid
  cells on the currency change only, never on a live tick.
- Tests: `frontend/src/lib/__tests__/data/portfolioStore.test.js`,
  `frontend/src/lib/__tests__/data/fundsAggregate.test.js`,
  `frontend/src/lib/__tests__/data/derivativesMath.test.js`,
  `frontend/src/lib/__tests__/data/wave2ConsolidationSourceGrep.test.js`,
  `frontend/e2e/wave2_payoff_day_model_pnl_chip.spec.js`.

**NavStrip Exp P&L silent-partial-sum flicker: freeze to the last complete total; anchor selection made order-independent (2026-12-14; commit `a676005bc`)** —
- **Confirmed live.** The NavStrip Exp P&L pill (P:4) flickered between +₹14.68L (correct) and −₹1.12Cr
  (wrong). One F&O leg's spot was transiently unavailable, so its `exp_pnl` resolved null. The total then
  silently summed only the remaining legs, with no sign that it was partial.
- **Freeze rule.** `resolveExpPnlTotal()` ([nav.js:343](../../frontend/src/lib/data/nav.js#L343)) freezes the total to
  `lastCompleteTotal` on a gap and marks it stale. The pill carries `.ps-exp-stale` and a `STALE@` title. A
  stale-to-fresh transition logs `exp_pnl_stale_transition` with before, after and delta
  ([nav.js:349-361](../../frontend/src/lib/data/nav.js#L349)), so a recurrence can be diagnosed from the logs.
- **Determinism.** `computeRootSpotCache()` in [portfolioStore.svelte.js:126](../../frontend/src/lib/data/portfolioStore.svelte.js#L126)
  picked the anchor row per root in a single pass. When a root held both a future and an option, the result
  depended on array order and could flip between the front-month tick and the real anchor. Pass one now picks
  one anchor row per root regardless of order.
- Invariant: a partial Expiry P&L sum is never shown as a whole-book total. On a gap, the last complete total is
  frozen and marked stale. The anchor contract for a root never depends on row order.
- Tests: `frontend/e2e/navstrip_exp_pnl_freeze_on_gap.spec.js`,
  `frontend/src/lib/__tests__/data/portfolioStore.test.js` (the `computeRootSpotCache` "Fix 2" order-independence block).


**Frontend showed months-old futures prices on a closed weekend; four-layer LTP staleness fix and store-derivation sweep (2026-12-14; commit `e0dc07d9c`)** —
Confirmed live incident, with device screenshots. A browser showed `GOLD27FEBFUT` at ₹1,61,600 (GOLD's early-
September price) and `GOLDM27JANFUT` at ₹1,44,499 (mid-November) on a closed weekend. The same symbol showed the
wrong price at one moment and the correct one later, which rules out wrong-contract or cross-symbol mapping. The
server tick buffer, virtual-root alias and LKG caches were independently verified clean, so the cause was in the
browser store, in three layers plus one back-compat gap.
- **Layer 1: refresh stamp only on a genuine refresh.** `buildUnderlyingQuoteUpdateWithMeta()`
  ([underlyingQuoteUtils.js:107](../../frontend/src/lib/data/underlyingQuoteUtils.js#L107)) returns `{quotes, refreshed}`.
  A root missing from the response is skipped (line 122). A zero-LTP carried-forward value keeps its prior
  `ltp_at` (lines 162-165). `underlyingSpotStore.svelte.js` clears `_staleHydratedRoots` only for roots in that
  `refreshed` set ([:202](../../frontend/src/lib/data/underlyingSpotStore.svelte.js#L202), [:210-212](../../frontend/src/lib/data/underlyingSpotStore.svelte.js#L210)).
  Re-stamping a carried-forward value as current was the defect.
- **Layer 2: per-field `ltp` staleness.** `touched_at` was advanced by unrelated fields (volume, OI, close), so a
  stale `ltp` could ride on that churn indefinitely. `computeSymbolMerge()` now stamps `ltp_written_at` on every
  accepted `ltp` observation, including an identical value once the stamp is older than `STALE_THRESHOLD_MS`
  ([symbolStoreArbitration.js:349-372](../../frontend/src/lib/data/symbolStoreArbitration.js#L349)). A stored `ltp` whose
  own `ltp_written_at` is older than `LTP_FIELD_STALE_MS` (7 days, [:205](../../frontend/src/lib/data/symbolStoreArbitration.js#L205))
  is cleared on the next write ([:414-421](../../frontend/src/lib/data/symbolStoreArbitration.js#L414)). A symbol with no
  writes at all never reaches this code, so the ordinary weekend freeze is untouched.
- **Layer 3: prune.** `_hydrate()` in [symbolStore.svelte.js:200-209](../../frontend/src/lib/data/symbolStore.svelte.js#L200)
  skips an entry whose `touched_at` is 0 or older than `_PRUNE_AGE_MS`. A 0 means no accepted write ever happened.
  An earlier test had pinned the reverse.
- **Layer 4: pre-fix cache back-compat.** Entries cached before layer 2 have no `ltp_written_at`, so layer 2 cannot
  reach them. `_hydrate()` ([symbolStore.svelte.js:220-239](../../frontend/src/lib/data/symbolStore.svelte.js#L220))
  blanks such an `ltp` only when its `ltp_ts` predates `sessionBoundaryMs()`. A value from today's session is kept.
- **Store-derivation sweep, same commit.** Per the standing rule that such audits must be whole-tree, not sampled,
  four surfaces that re-derived a price or anchor independently now read shared resolvers: the SymbolPanel Chain
  header chip ([resolveUnderlying.js:420](../../frontend/src/lib/data/resolveUnderlying.js#L420) `resolveChainHeaderChip()`),
  the OrderTicket underlying chip ([OrderTicket.svelte:1459-1471](../../frontend/src/lib/order/OrderTicket.svelte#L1459)),
  the OrderDepth "Prev" chip, which now prefers `symbolStore`'s `close` over the 2s REST poll's own `ohlc.close`
  (Kite's `ohlc.close` is BHAV-copy-sourced and stale overnight; [OrderDepth.svelte:145-150](../../frontend/src/lib/order/OrderDepth.svelte#L145)),
  and the derivatives Legs PROXY badge ([lotsForRow.js:216](../../frontend/src/lib/data/lotsForRow.js#L216) `proxyEffQty()`,
  used at [CandidateLegRow.svelte:652](<../../frontend/src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte#L652>)).
  `filterHeldRowsByContractMonth()` ([resolveUnderlying.js:461](../../frontend/src/lib/data/resolveUnderlying.js#L461))
  stops an unheld ticket borrowing another held month's anchor for the same root. The ticket pre-filters rows
  before calling the resolver (OrderTicket.svelte:1470).
- **LIMIT auto-fill trusts only a real tick (money-adjacent).** `isTimestampStale()` returns false for `ltp_ts <= 0`,
  which is what every REST publisher writes. A REST-origin price could therefore override the ticket's own fresh
  2s depth poll. The store value is now used only when `snap.ltp_ts > 0` and not stale
  ([OrderTicket.svelte:1363-1367](../../frontend/src/lib/order/OrderTicket.svelte#L1363)).
- **Underlying header for MCX/CDS option tickets.** `rootOf()` resolves only MCX/CDS futures roots and passes an
  option symbol through unchanged, so the underlying-spot header never rendered for an MCX/CDS option ticket
  (e.g. `GOLD26DEC125000CE`). `_underlyingSymbol()` ([OrderTicket.svelte:1409-1421](../../frontend/src/lib/order/OrderTicket.svelte#L1409))
  now falls back to `decomposeSymbol()`'s root when `rootOf()` does not resolve. This also covers a far-month MCX
  future with no seeded virtual-root slot. This was a pre-existing bug, separate from the anchor-contract fix.
- Invariant: a stored price is blanked by its own write stamp, never by a sibling field's activity, and an
  entry cached before the stamp existed is judged by its own `ltp_ts` against the session boundary. A REST-origin
  `ltp` never overrides a live tick or a fresh depth poll.
- Tests: `frontend/src/lib/__tests__/data/symbolStoreArbitration.test.js` (`LTP_FIELD_STALE_MS`;
  `computeSymbolMerge — ltp_written_at stamping (Defect 4)`); `frontend/src/lib/__tests__/data/symbolStoreMergeWiring.test.js`
  (drift guard; hydrate back-compat blank); `frontend/src/lib/__tests__/data/underlyingSpotStore.test.js`
  (`buildUnderlyingQuoteUpdateWithMeta — refreshed-root classification (Fix A)`);
  `frontend/src/lib/__tests__/data/resolveUnderlying.test.js` (`resolveChainHeaderChip`,
  `filterHeldRowsByContractMonth`); `frontend/src/lib/__tests__/data/legDisplayAccessors.test.js` (`proxyEffQty`);
  `frontend/e2e/order_ticket_underlying_anchor_resolver.spec.js`; `frontend/e2e/symbol_panel_chain_ltp_resolver.spec.js`.

**Payoff chart what-if DTE slider (`as_of_days`) — backend bypasses its cache, the frontend never caches a what-if response (2026-12-15 doc entry; feature predates this date)** —
The Payoff chart's `.payoff-dte-shell` slider reprices the "today" curve as if N days remained to expiry. This replaces the dangling `CLAUDE.md "Payoff chart what-if DTE slider"` citation in `api.js`, which no longer resolves.
- **Request.** `fetchStrategyAnalytics(legs, {as_of_days})` ([api.js:1285](../../frontend/src/lib/api.js#L1285)) sends `as_of_days` (default `null`; null is a byte-identical no-op for every other caller).
- **Backend.** `StrategyRequest.as_of_days` ([options.py:797](../../backend/api/routes/options.py#L797)) is clamped to `[0, current_dte_days]` by `_strategy_resolve_as_of_elapsed()` ([options.py:2024](../../backend/api/routes/options.py#L2024)) and applied by `_strategy_apply_as_of_days_override()` ([:2046](../../backend/api/routes/options.py#L2046)). A non-null value ALWAYS bypasses the leg-curve cache (no get, no put), so a drag never poisons the cached default curve. The response-cache key includes `as_of_days` whenever set ([options.py:275-281](../../backend/api/routes/options.py#L275)), so one drag value never reads back a sibling's response.
- **Frontend.** The derivatives page owns `_asOfDays` ([+page.svelte:4935](<../../frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L4935>)); `_onPayoffAsOfDaysChange()` calls `loadStrategy({force: true})`. `loadStrategy` calls `_saveCache()` only when `_asOfDays == null` ([:5201](<../../frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L5201>)), so a what-if curve is never persisted and a reload always shows the real current DTE.
- **Reset.** `_asOfDays` returns to `null` on every underlying switch ([:2118](<../../frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L2118>)).
- **Decimal DTE (slider, badge, payoff DTE readout only; chips and Legs stay calendar days).** DTE = time to the nearest selected expiry's own contract close / 24h (`liveDteDays()`, ticked every 5s), rounded UP to 0.1 so 0.0 appears only at the close. Null `_asOfDays` = live, follows the clock; any position below live (0.0 included) is a fixed what-if until Reset, clamped to the time left. Crossing the close drops the what-if and refetches. The live Today curve stays broker-matched, also after the close. Known gap: the backend prices MCX agri roots to the non-agri close. Test: `e2e/derivatives_payoff_decimal_dte.spec.js`.
- **Today-curve offset in what-if.** While `_asOfDays != null` only the market-minus-model calibration is dropped; realised / closed-leg P&L stays, so the Today curve gets the same offset as the Exp curve (`todayCurveOffset()` in `lib/data/dteSlider.js`) and the two coincide at 0 DTE. The pills treat the adjustment as 0 (Market = Model). A calendar book ages every leg by the same calendar time, so far legs keep their remaining value on both curves. Tests: `e2e/derivatives_payoff_0dte_parity.spec.js`, `dteSlider.test.js`.
- Invariant: a what-if response is never cached on either side (backend leg-curve cache bypass, frontend `_saveCache` guard) and never carries over to another underlying or a reload.
  Tests: `backend/tests/test_options_as_of_days_reprice.py`.

**Exchange rank, instruments index, header chips, ticket exchange and closed lots — symbol/exchange SSOT follow-ups from the 1-week audit (2026-12-15)** —
- **One `exchangeRank()`.** `exchangeRank(exch)` ([exchangeSegment.js:65](../../frontend/src/lib/data/exchangeSegment.js#L65)) is registry order (lower wins, MCX before NCO; unknown ranks last). `anchorQuoteKey.js`, `instruments.js` and `symbolStoreArbitration.js` all import it. The cross-exchange demotion classes in `symbolStoreArbitration.js` (`_GUARD_CLASSES`) come from the generated `exchanges.json` key `demotion_classes` (currently `[[NFO,BFO],[CDS,BCD],[MCX,NCO]]`), emitted by `scripts/generate_exchange_artifacts.py`; drift test `backend/tests/test_exchange_artifacts_drift.py`, SSOT test `frontend/src/lib/__tests__/data/exchangeRankSsot.test.js`.
- **Feed-order-independent instruments index.** In `instruments.js` the `byTradingsymbol` map and the per-family exchange both replace a stored row only when the incoming exchange outranks it ([instruments.js:171-195](../../frontend/src/lib/data/instruments.js#L171)), so an NCO-before-MCX feed still ends on MCX. NCO-only contracts stay reachable through `_byTradingsymbol`.
- **`NavCombobox.svelte`.** The navbar mode selector and currency selector share one trigger/listbox component ([NavCombobox.svelte](../../frontend/src/lib/NavCombobox.svelte); `(algo)/+layout.svelte` uses `prefix="mode"` and `prefix="currency"`), replacing two copies of the portalled-dropdown code.
- **Scoped header-chip resolver; MCX underlying future is data-driven.** `resolveScopedHeaderChip()` ([resolveUnderlying.js:588](../../frontend/src/lib/data/resolveUnderlying.js#L588)) is the one resolver for both SymbolPanel's Chain chip and OrderTicket's underlying chip. It scopes held rows by `targetMonth` or `targetExpiryIso`. For an OPTION scope on an MCX root with no held anchor it shows the front-month fallback only when that IS the option's real underlying future (`mcxUnderlyingFutureForExpiry()` / `resolveMcxOptionUnderlyingFuture()`: the earliest listed MCX future with expiry on or after the option's, the frontend mirror of the backend rule in mcx-expiry.md). Otherwise the chip is blank, never a wrong price. The hardcoded `MCX_WIDE_CYCLE_ROOTS` list is gone.
- **OrderTicket has one `_effExchange`.** ([OrderTicket.svelte:1077](../../frontend/src/lib/order/OrderTicket.svelte#L1077)) `String(_exchange || _resolvedExchange || exchange).toUpperCase()`, read by every submit/preflight/margin site. There is no silent `|| 'NFO'` default: an empty value blocks Submit with "Exchange not resolved — pick a symbol" ([:1983](../../frontend/src/lib/order/OrderTicket.svelte#L1983), [:2451](../../frontend/src/lib/order/OrderTicket.svelte#L2451)).
- **Picker passes its real exchange back to the host.** SymbolPanel's `onSymbolChange(sym, exchange?)` ([SymbolPanel.svelte:186](../../frontend/src/lib/SymbolPanel.svelte#L186), call at [:2595](../../frontend/src/lib/SymbolPanel.svelte#L2595)) now carries the picked row's exchange, so a stale `?exchange=` URL param on the host cannot override the picker's choice.
- **Closed positions show their actual closed lots.** [closedQty.js](../../frontend/src/lib/data/closedQty.js): `closedContractsFor(r)` = `min(max(oq,0)+day_buy, max(-oq,0)+day_sell)`; `closedLotsFor(r, inst)` divides by `row.lot_size` (preferred) or the instruments cache `ls`, falling back to the backend `row.lots`; `closedDisplayContracts(r)` prefers a stamped `_closedQty`. `splitClosedReopened` ([expiryPnl.js:583](../../frontend/src/lib/data/expiryPnl.js#L583), [:606](../../frontend/src/lib/data/expiryPnl.js#L606), [:660](../../frontend/src/lib/data/expiryPnl.js#L660), [:683](../../frontend/src/lib/data/expiryPnl.js#L683)) stamps `_closedQty` on closed pieces (for a reopened row with a nonzero overnight quantity it is the overnight-portion size, to keep lots and closed-piece P&L consistent). Legs, Pulse and the Performance Lots/Qty cells read it, so the closed piece no longer duplicates its open sibling's quantity. **Partial fix:** `PositionRow` ([schemas.py](../../backend/api/schemas.py)) has no `lot_size` field yet, so on a cold instruments cache the lots fall back to the backend `lots`. Groww hardcodes `overnight_quantity = 0`, which can undersize a hidden overnight close. Kite net-row `buy_quantity` semantics and Dhan MCX closed-row units were unverified at build time.
- **Country helpers.** [countryMath.js](../../frontend/src/lib/data/countryMath.js) adds `accountInCountry()` and `isCountryNarrowed()` (used by MarketPulse and PerformancePage instead of per-page copies), alongside `rowInCountry`, `filterAccountsByCountry`, `countryForExchange`, `isCashExchange` and `kindExchangeFallback`. Country filtering is display-level only (no order-time country check).
- Invariant: exchange precedence is one function (`exchangeRank`), a header chip never shows a front-month price under a different real underlying contract, a ticket never submits with an unresolved exchange, and a closed position displays the size that was actually closed.
  Tests: `exchangeRankSsot.test.js`, `instrumentsExchangePriority.test.js`, `closedQty`/`lotsForRow.test.js`, `countryMath.test.js`, `resolveUnderlying.test.js`; the wrong-symbol e2e `order_ticket_symbol_change_submits_new_symbol.spec.js`.


## Hard rules (summary, moved from CLAUDE.md 2026-12-26)

Read these before touching this area; the sections below hold the full mechanism and tests.

- *Paired / Exp Close (issue 179)*: covered and to-close lots come only from the server close plan; an unknown or re-planning leg shows "—", never 0. Paired adds the open positions the plan does not know, but never a contract that has closed (`planToPairedRows`, #177); Legs still lists it.
- *One underlying quote (#186/#187)*: grids and payoff read `underlyingQuote(root, {expiryIso?})` (`underlyingSpotStore.svelte.js`); contract, price, previous close and change % come from that one object. The previous close is one settlement value per contract (`pickSettlementRows`), never the last account's row, and never one written before the 08:00 IST session boundary. `derivationSsotGuards` counts raw quote/close field reads outside the owner modules; counts only go down.
- *Cross-account aggregates must not freeze on single-account d*: a per-account stale flag never blocks the cross-account aggregate or causes a false 0.
- *Module-level fetch caches must never cache a failure as a tr*: a module-level "fetch once, cache forever" pattern must distinguish "fetch failed" from "fetch succeeded with nothing" — only the latter is a valid, cacheable answer.
- *Single arbitrated value per field, enforced in `symbolStore`*: a `symbolStore` consumer never reads a `day_change`/`day_change_pct` that was not derived from the `ltp`/`close` pair the store currently holds. A REST `ltp` is never permanently locked out …
- *Mobile page header never wraps; footer top-aligns; status pi*: header overflow is absorbed by a shrinking child (AlgoTimestamp's scroll), never by wrapping the row. Button groups are always pinned and visible.
- *Frontend SWR extension*: a store read from inside a `$derived` stays a pure read. Tier-2 hydration, or any other `$state` write, belongs in the effect or onMount that calls it, never inside the read function.
- *Position state badge system*: it does not consult `pair_group_key` for any execution decision. `AlgoOrder.parent_order_id` remains the only order-level pairing signal execution paths read.
- *Draft positions*: a draft row is never counted in an order-status chip. The payoff toggle narrows only `source === 'draft'` legs, and only through `_isLegEnabled`. It never hides the Legs or Positions grid …
- *Draft sweep at market open, and the unified draft gesture (2*: a draft row's gesture opens the one unified menu, like every other row. Selection for clear is reached only through that menu's item, never through a bare gesture.
- *Underlying-block-order preservation in grid sort composition*: never let an account/pair sort run before a block-anchor computation reads the result — composition order is critical to preserve cross-option grouping.
- *Hand-rolled-grid column sort SSOT*: an account/pair-group sort composition's "no explicit sort" path must stay byte-identical to its pre-column-sort behaviour; a new explicit sort mode only ever REPLACES the default …
- *Derivatives Legs view is a three-mode dropdown*: each mode's no-explicit-sort path is a pure grouping choice. An active column sort still overrides it at the same structural point.
- *Derivatives Legs grid*: a `.cand-grid` row-type template must emit exactly one DOM child per grid track. Adding or removing a column, such as St, requires updating every row type's markup and its matching …
- *Derivatives Legs dropdown narrowed; Greeks header decoration*: the Risk & EV header's visible cell count and the grid's actual track count are driven by the identical `@media (min-width: 1180px)` query, so they can never disagree.
- *6D-audit fix batch*: a masked account string is only safe as a filter key when it is provably unique — i.e., the account is registered via `register_accounts()`. An unregistered account's mask must never be …
- *Payoff-clip chart parity with the live Payoff chart*: the payoff-clip's position overlay shows exactly the leg(s) that caused a given frame's transition, never the full currently-held book; the payoff curve itself always reflects the full …
- *Payoff chart Holdings and Draft toggles relocated to the can*: the two toggles render only in the canvas corner. The bottom legend keeps its Today, Day, Exp P&L, Breakeven and Spot chips, and no toggle overlaps the zoom pill.
- *Curve offsets use the curve's leg set (#167)*: a payoff curve offset never reads a view- or tab-scoped row set.
- *Exp P&L session-boundary fix*: Exp P&L session boundary is always derived from the trading-session-date convention, matching `_SESSION_ANCHOR_CUTOFF_TS_SQL` and the Day P&L / nav rules elsewhere in CLAUDE.md.
- *Derivatives frontend parity*: the derivatives views agree on one session boundary, one F&O classifier, and one anchor contract.
- *Navbar currency selector*: a currency switch never changes a non-money value (Volume, OI, percentage) or a backend-generated string. A missing rate shows ₹ with a `*` marker, never a fabricated converted number. A …
- *Payoff overlay = grids (#186)*: for the same contract the overlay's LTP and Chg % are read off the grids' own `underlyingQuote` object (contract = the strategy's pricing future, else the held anchor of the selected expiry). The strategy's own `spot` / `spot_prev_close` stand in only for that same contract, the close only from a fetch in the current session.
- *Payoff chart spot*: the Payoff chart never shows a blank for an unresolved spot without saying whether it is loading, in error, or unavailable. A price is never shown under a label that names a different …
- *Frontend money-value SSOT consolidation; currency-switch ref*: every money figure reads one shared store value per concept. A currency switch refreshes grid cells on the currency change only, never on a live tick.
- *NavStrip Exp P&L silent-partial-sum flicker: freeze to the l*: a partial Expiry P&L sum is never shown as a whole-book total. On a gap, the last complete total is frozen and marked stale. The anchor contract for a root never depends on row order.
- *Frontend showed months-old futures prices on a closed weeken*: a stored price is blanked by its own write stamp, never by a sibling field's activity, and an entry cached before the stamp existed is judged by its own `ltp_ts` against the session …
- *Payoff what-if DTE slider*: a what-if (`as_of_days`) response is never cached on either side (backend leg-curve cache bypass, frontend `_saveCache` guard) and never carries over to another underlying or a reload.
- *Exchange rank, header chips, ticket exchange, closed lots (2026-12-15)*: exchange precedence is one function (`exchangeRank`), a header chip never shows a front-month price under a different real underlying contract, a ticket never submits with an unresolved exchange, and a closed position displays the size that was actually closed.
- *Full screen fills the card (2026-12-30)*: a full-screen card uses `.fs-card-on` plus the shared fill classes; no component sizes itself from the viewport height (guarded by `data/fullscreenFit.test.js`). See "Full screen" below.
- *One lot-size rule (#187)*: `lotSizeFor(symbol, row?)` (`data/instruments.js`; pure form `lotSizeFrom(inst, row)` in `data/lotSize.js`) is cache `ls`, else `row.lot_size`, else 0. 0 means unknown: block or show unknown, never assume 1. F&O submit sizing (`resolveRequestQty`) stays cache-only.
- *One funds element (#187)*: `portfolioStore.funds` (`buildFunds` in `data/fundsAggregate.js`) holds cash (`liveCashOf`), margins, collateral, utilisation and `account_stale`, per account and total; `total` is null before the first poll. A degraded poll is shown and flagged stale, never frozen or zeroed.

## Full screen

One mechanism, in `app.css` next to `.fs-card-on`:

- `.fs-fill`: the element that takes the remaining height (grid, chart, list). Floor `--fs-fill-min` (default 240px); the card scrolls below that.
- `.fs-pass`: every wrapper between the card and a `.fs-fill` element. A missing one silently stops the fill.
- `.fs-split`: a stack of equal panels sharing the height (simulator and replay charts).
- The card itself is forced opaque, and a card opened inside a sheet modal fills the sheet.
- No empty band: containers, charts and panes grow with the height (#178); list items do not. `.fs-sheet` marks an always-full sheet (Activity log, Order entry) so the same classes apply there.
- `.fs-rows` (+ `.fs-rows-in` inside a separate scroll box): a list, card grid or CSS-grid table. The container fills the space; rows and cards keep their natural size, packed at the top, and scroll when many. Never stretch one row or card to use up height. `.fs-empty` is an empty-state placeholder; `.fs-column` a scroll panel whose list takes the height left.
- ag-Grid: `fitCardWhileFullscreen()` (`data/fullscreenFit.js`, started by `DefaultSizeButton`) covers every grid wired through `attachColumnWidths`. Columns stretch when underfilled (never icon columns or ones the user sized); rows keep their height; an auto-height grid switches to normal layout so the grid box fills the card. Exit restores both.
- With a search filter that matches nothing there are no rows to grow; the empty grid body keeps the card.
- Kept special: McpChat (phone keyboard rules), the Legs `.cand-grid` three-row template that pins TOTAL, the Performance page cards (their full-screen buttons are off: its only mount passes `showGridControls={false}`).
- Spec: `e2e/fullscreen_fill.spec.js` (all surfaces at 1700x1000, 1280x720, 375x812; empty-band check).

## UI primitives (Sprint 2 phase A, 2026-12-17)

Shared tokens and components every new surface must use instead of raw literals. Defined in
`frontend/src/app.css` (header index) and `frontend/src/lib/`. A Vitest ratchet
(`src/lib/__tests__/uiTokenGuards.test.js` + `uiTokenGuards.allowlist.json`) counts raw hex/rgba,
bare `z-index` literals and `text-[#hex]` per file: counts may only go down (regenerate with
`UPDATE_UI_TOKEN_ALLOWLIST=1 npx vitest run src/lib/__tests__/uiTokenGuards.test.js`; the update refuses to raise a count).
`text-[#hex]` is at 0 and banned outright.

**Breakpoint.** 640px is the one canonical phone cut. Legacy 600/720px queries are migrated opportunistically.

**Colours.** `--c-sky` (#7dd3fc) is the info colour for text/pills/notices; `--c-info` is CYAN (#22d3ee, interactive
affordance) — distinct on purpose. Alpha scale: `--algo-<colour>-<NN>` (amber/red/green/cyan/sky), neutrals
`--white-03..12`, `--slate-10/18/25/30/40`, `--black-45/55/60`. `--text-pos`/`--text-neg` back `.pos`/`.neg`
(`.cell-pos`/`.cell-neg` remain the grid cell classes). `--text-accent/-cash/-violet` were unused and deleted.

**Overlays / stacking.** `--overlay-backdrop` (+ `--overlay-backdrop-blur`); z ladder additions with values equal to the
literals they name: `--z-footer` 40, `--z-page-header` 45, `--z-subnav` 48, `--z-strip` 49, `--z-popover` 60,
`--z-popover-top` 61, `--z-chart-overlay` 80, `--z-overlay` 200, `--z-banner-under` 249, `--z-banner` 250,
`--z-card-fullscreen` 9998, `--z-card-fullscreen-top` 9999 (app.css's own fullscreen rules already use them).

**Spacing.** `--sp-1..--sp-6` = 0.2 / 0.3 / 0.4 / 0.5 / 0.75 / 1 rem.

**Cream (public) theme.** `--cream-*` (`gold #c8a84b`, `ink #1a2744`, `paper`, `card`, `line`, `bg`, `green`, `field-*`, …) and
`--card-stop-base/mid/hi` for the dark gradient stops. Select and MultiSelect share one light block,
`.rbq-field-light` in app.css (components only keep their few component-specific light rules). StaleBanner, Toast,
EmptyState, InfoHint chip, Pill, Switch and Notice have `.card-theme-cream` paths (InfoHint's portalled popout stays dark).

**Components.**
- `Pill.svelte` — `tone` long|short|info|action|muted|warn|stale (default muted), `size` sm|md
  (default sm), optional `title` (rendered as an InfoHint chip beside the pill).
- `Switch.svelte` — `role="switch"` checkbox, bindable `checked`, `disabled`, `label` (visible
  name) or `ariaLabel` (name when no visible label), `onchange(checked)`.
- `Notice.svelte` — inline banner, `tone` info|warn|error|success (default info), optional `icon`
  glyph override. `warn`/`error` use `role="alert"`; `info`/`success` use `role="status"`.
- `ModalShell.svelte` — opt-in `size` sm|md|lg|full (`--modal-w-*`, capped to viewport − gutter so 320px phones never overflow);
  no `size` = unchanged. Default `zIndex` is `var(--z-modal)`; backdrop uses `--overlay-backdrop`.
- `icons/TrendIcon`, `icons/ExpandIcon` (numeric `size`, default 13px), `icons/CloseIcon`
  (`size` md|sm, 24-grid or 14-grid glyph) — only paths that were repeated in >= 2 files.
- Pure logic lives in `lib/utils/uiPrimitives.js` (Vitest: `uiPrimitives.test.js`). Browser coverage: the unlinked
  `/ui-primitives` route (`frontend/src/routes/ui-primitives/+page.svelte`) + `e2e/ui_primitives.spec.js`.
- Adoption is partial. Existing modals, pills, buttons and tabs are not yet migrated to these
  components (tracked in `.claude/plans/backlog/2026-12-18-implementation-backlog.md`); new surfaces use them.

**Phase B1 adoption (lib/**, 2026-12-17).** Raw colour literals in `lib/**/*.svelte` style blocks and markup
style/SVG-paint attributes now use the tokens above wherever the token value is byte-identical (script/JS strings,
canvas, near-match alphas and the cream theme's own literals were left alone on purpose). Added `--algo-amber-40/-50`,
`--algo-red-40`, `--c-white` (each repeated >= 10x), `--z-tour` (110) and `--z-confirm` (400); z-index literals in
PositionStrip/DefaultSizeButton/banners/SymbolPanel/ChartWorkspace/TourModal/ConfirmModal/PnlAnalysis map to `--z-*`.
Identical `--font-numeric` stacks use the token; numeric roots gained `tabular-nums`; under `(hover: none) and
(pointer: coarse)` `.algo-icon-btn` and `.canonical-modal-header > button` get a >= 44px `::after` hit area; page-chrome
lib components use the 640px cut. Bespoke popovers (BrokerHealthBadge, RefreshButton, PositionStrip breakdown,
NavCombobox, ChartWorkspace overlay panel) are anchored, not centred, and ShortcutCheatsheet/NavCardBreakdown/ConfirmModal
use a different backdrop alpha/width than `--overlay-backdrop`/`--modal-w-sm`, so they stay bespoke rather than change
look. Parity is proven by `e2e/ui_token_parity_b1`, `ui_z_index_parity_b1`, `ui_typography_parity_b1`,
`ui_phone_chrome_tap_b1`, `ui_icon_adoption_b1` plus before/after computed-style snapshots.

**Classes.** `.tabular`, `.pos`, `.neg`, `.spin`; `.algo-btn` with tone modifiers `-primary -action -amber -danger -buy -sky -ghost`
(built on `--btn-*`; Tailwind safelists `algo-btn*` because tones are often composed dynamically). Keyframes `rbq-spin`,
`rbq-pulse`, `rbq-fade`, `rbq-flash` live once in app.css. PnlAnalysis's private button is now `.pa-btn`.

**Payoff pills open labelled popups; duplicated overlay rows hide while the spot is in view (2026-12-20).** The two bottom-of-spot-line pills in `OptionsPayoff.svelte` are clickable (transparent HTML `button.payoff-pill-hit` over the click-through foreground SVG; Enter/Space; 44px-tall hit area via an outward `::after`, Day extends up and Exp down so they never overlap) and open the shared `InfoHint` panel popup (outside click / Escape close). Day pill: "Day P&L" and "Day Model P&L". Exp pill ("Mark / Model / Exp P&L"): "Mark P&L" (`today_value - realizedPnl`), "Model P&L" (`curveAtSpot.today_value`), "Exp P&L" (`curveAtSpot.expiry_value`), each with a one-line meaning. Popup values use the same `fmtSignedMoney` / `fmtPillPart` formatters and variables as the pill labels, so they cannot disagree. The stat overlay rows Day P&L, Day Mdl P&L, Mark P&L, Model P&L and Exp P&L (unchanged markup and guards) now render only when `_spotOutOfView` (`!(spot >= sMin && spot <= sMax)`, the pills' own hide condition); LTP, Chg %, DTE and IV always render (the Legs and Close rows were removed 2026-12-20: the leg count rides on `.payoff-stats[data-leg-count]` plus its title, the previous close in the Chg % hint). Specs read the figures through `e2e/fixtures/payoffPills.js`; new coverage in `e2e/payoff_pill_popups.spec.js`.

**Payoff decision overlays (2026-12-20).** `OptionsPayoff.svelte` takes an optional `decision` prop `{maxProfit,maxLoss,pop,ev}` (null default: SimulatorPanel and any other caller render nothing extra). The derivatives page puts it in `_payoffSnapshot` (so it is cached with the curve it belongs to) from the same `_mergedRisk` / `_mergedPop` / `_mergedEv` the Risk & EV card reads. All logic lives in `lib/payoff/`: pure `payoffDecisionStats.js` (expected move `spot·IV·sqrt(DTE/365)`, σ band clamped to the x-domain, nearest-breakeven distance in % and σ, capture levels, formatters; null never becomes 0), `PayoffDecisionRows.svelte` (stat rows **Max P/L**, **BE dist**, **POP**, labels are InfoHint triggers; rendered only while the spot is in view, same `_spotOutOfView` condition as the pill-duplicate rows, so the overlay never grows), `PayoffDecisionLayer.svelte` (SVG drawn behind the curves, right after the profit/loss fills) and `PayoffDecisionChips.svelte` (legend chips **1σ/2σ** band and **Capture** hairlines at 50% / 90% of max profit, else of positive EV, matching the auto-close agent's 90% rule). Chips default OFF and persist in `localStorage['rbq.payoff.decision.v1']` (`payoffDecisionPrefs.svelte.js`); off means no extra SVG nodes. Capture labels sit at the right edge and are skipped inside the top-right toggle/zoom stack, the bottom pill band, and within 12px of the net-cost label (the line is still drawn). **IV what-if slider not built:** `/api/options/strategy-analytics` has no IV-shift parameter (only `as_of_days`); needs a backend change first. Tests: `src/lib/__tests__/payoffDecisionStats.test.js`, `e2e/payoff_decision_overlays.spec.js`.

**One stale indicator: `S@HH:MM` (2026-12-22).** `StaleBadge.svelte` is the only staleness marker, shown ONLY in the page header (never in a card header; STALE_SCOPES holds page scopes only, guarded by `stale_badge_page_header_only.spec.js`): an amber pill (S in a circle, then the IST time) mounted immediately before the button group, in `PageHeaderActions.svelte` (`.pha-wrap`, scope from `scopeForPath(route)`). The only signal source is `lib/data/staleSignal.js`, and it collects reasons from EXISTING signals only: dataStore `meta.fetchFailed` / `meta.degraded` / `meta.hydratedStale` / `store.error` (with `store.lastFetch` as the last-good time) for the book/orders stores, the `tickStaleness` watchdog (`sinceMs`), and per-page extras pushed through `setStaleExtras(owner, reasons)` (derivatives: strategy last-known-good / expired-cache restore, backend `spot_source` / `ltp_source === 'cached'`, spot tick past `STALE_THRESHOLD_MS`; reasons built by `lib/derivatives/staleReasons.js`). No new backend signal. Invariants: the badge is never shown while every market is closed (a frozen closed-hours snapshot, an expired-TTL hydration and a quiet tick stream are the expected state); the time is the OLDEST real capture time among the stale reasons, `--:--` when unknown, never a serve or now time; the popup (InfoHint, no native title) lists each item "Label: last good HH:MM · note"; the slot never takes flex width on a phone (<600px: absolutely positioned over the title/timestamp, solid background, `--z-popover`) so the button group never wraps or moves. The old per-widget markers (RefreshButton TICKS STALE, payoff spot STALE pill, payoff CACHED / LAST-KNOWN-GOOD badge) were removed; `.payoff-stale-badge` stays only for the non-staleness degraded reasons (FROZEN / FALLBACK SPOT / PREV-CLOSE SPOT / EST LTP) and the per-account `STALE@HH:MM` cell tag in `pulseColumns.js` is a different, row-level marker. Specs: `stale_badge.spec.js`, `tick_staleness_*.spec.js`, `derivatives_payoff_spot_stale_tick.spec.js`, `swr_stale_cache_hydration_tab_return.spec.js`; Vitest `staleSignal.test.js`.

**Closed-market chain and ticket show the last LTP; draft button look; Modify footer (2026-12-23, issue #24)** — when the chain's own exchange (`segmentOpenForExchange`, held in `$state` and refreshed from the `marketOpenStore` subscriber, never read inside a `$derived`) is closed, each chain cell shows the row's `ce_ltp`/`pe_ltp` (new `ChainQuoteRow` fields) under a "· last LTP" header label instead of bid/ask, and a staged leg is priced at it. The ticket keeps polling the quote (it feeds pricing and submit gating) but `OrderDepth` draws a single "Market closed · last LTP" line instead of the ladder. A draft button keeps the normal BUY/SELL/basket colours and carries only the shared `.draft-d-prefix` circled D (both footers); the shared footer packs its buttons to the right edge on the same row as the margin chip. In Modify mode `SymbolPanelFooter` labels the submit "Modify Order" and adds Cancel Order, which bumps `triggerCancel` so `OrderTicket._cancelOrderClick` stays the only cancel path; no D prefix in modify mode.
- Invariant: a closed-market chain never labels a stale bid/ask as live; a single "last LTP" value is shown with an honest label. The Modify modal never shows a bare BUY/SELL submit.

**Card header rules (#30, 2026-12-24)** — one shared `CardHeader.svelte` for every card title bar.
- Divider: `.ch-sep` is drawn only while the `middle` zone has rendered content (auto), or forced with the `separator` prop. Never pass an empty `{#snippet middle()}{/snippet}` to get a bar.
- Title: pass it through the `title` prop. Its colour is a token (`--ch-title-color`, `--c-action`); a hex/rgb literal for `.ch-title` / `.algo-card-title` / `--ch-title-color` is a guard failure.
- Info icon: a title-info `InfoHint` goes in the `left` snippet, right after the title (counts and timestamps follow it). It never goes in `prefix`, `middle` or `right`. An anchor-only hint (`hideButton`) that belongs to a chip is exempt. A title with a non-interactive label puts the hint on the (i) icon; a clickable label is its own trigger and needs no icon. Guard: `infoHintOutsideLeft` (allow-list empty); spec `pnl_panel_card_header.spec.js` pins the placement.
- Header chips (status, regression, count): use the shared `Pill` (`tone` long / short / info / action / muted / warn / stale), not a page-local chip class, when the look is a plain pill.
- Chip audit (#30 group I): the nine local chip classes (`afm-tier/sim/branch/topic`, `perf-reg-badge`, `payoff-stale-badge`, `expiry-id-chip`, `cc-pending-chip`, `topic-badge`, `slug-chip`) are NOT swapped for `Pill`: they are 3px-radius rectangles, tier-coloured by inline style, not uppercase or button-chrome, whereas `Pill` is a fully rounded uppercase pill. Use `Pill` for new chips; migrate an old one only when the look is meant to change.
- Controls: `CardControls` order is pinned: Refresh (only while fullscreen, or `refreshAlwaysVisible`), Search, Download, Fullscreen / Default size, right-aligned and `flex-shrink: 0` (`polish-round7`, `cardheader_separator` specs). Do not hand-wire these buttons beside a header; a card that needs them passes the props. A page-level `RefreshButton` lives in the page header, not in a card header. Known hand-wired exceptions kept as they are: SymbolPanel and OrderTicket header refresh, NavBreakdown and dashboard clusters (strict-mode specs pin them), ChartModal close, mcp audit refresh.
- Height: a title-only header is shorter than one with controls. A host that needs parity sets `--ch-min-height` on a wrapper; there is no global floor.
- Modal title bars: `<CardHeader modal title="...">` renders `.card-header.canonical-modal-header` (cyan modal chrome and title style carried by `--ch-*` tokens in `app.css`), no CardControls and no overflow detector; the close button (and any modal refresh) goes in the `right` snippet. Never hand-roll a `.canonical-modal-header` div. A cream-themed modal overrides `--ch-bg`, `--ch-border-bottom` and `--ch-title-color` (use `var(--cream-label)`, the champagne label token, not a hex) on its own wrapper.
- A CardHeader with `showControls={false}` and no use for the overflow probe (PriceChart head) also passes `detectOverflow={false}`: the probe observes the parent and, over a self-updating chart, tripped `effect_update_depth_exceeded`.
- Ratchet: `frontend/src/lib/__tests__/cardHeaderGuards.test.js` counts empty middle snippets, literal title colours, hand-rolled header classes and misplaced InfoHints per file against `cardHeaderGuards.allowlist.json`. Hand-rolled headers that cannot move (modal chrome, `<details>` summaries, page-level section headings, public pages) are listed with a reason; the list only shrinks.

## Estimated-price "*" marker (operator rule 2026-12-24)

A price that cannot be found is shown as the best estimate/proxy with a trailing `*`, never blank and never as confirmed. Same plain trailing `*` as the missing-FX-rate marker in `moneyFmt.js` (no extra CSS); an already-starred text is never starred twice.

- Source: backend `price_estimated` on `PositionRow` / `HoldingRow` (and `NavRow` from `GET /api/nav/`).
- SSOT: the flag rides with the LTP write. `symbolStoreArbitration.computeSymbolMerge` keeps `price_estimated` on the snapshot; an accepted ltp write sets it from the publisher (`publishPositionsRows` / `publishHoldingsRows` pass `r.price_estimated === true`), a write without the key (SSE tick, quote poll) leaves it, because pre-open the estimate IS the live last_price; it clears only on a genuinely new accepted price after the row's own exchange opened (`ctx.exchangeOpen` from `segmentOpenForExchange`); a stale-rejected write leaves it; a publisher flag flip on an identical price counts as a change. Day change and day-change % are recomputed from the held ltp, so they inherit the flag; there is no second flag.
- One helper module, `lib/data/priceEstimate.js`: `withEstMark(text, est)`, `estTip(est, base)` (tooltip `Estimated price (live price before the open / no settled close)`), `rowPriceEstimated(row)` (store snapshot of the row's quote symbol first, row flag fallback; a non-live sim/paper row uses only its own flag), `estFmt` / `estTipOf` (ag-Grid wrappers) and `navSessionEstimated`. The module stays free of `$state`; `symbolStore.svelte.js` registers its reader via `setEstSnapReader`.
- Surfaces: Pulse LTP and Chg % (both grids; `pulseColumns.js`, row flag set in `pulseUnified.js`), Performance positions and holdings LTP and Chg % (poll-sourced, row flag), derivatives Legs LTP and Chg % (`CandidateLegRow`, flag carried by `buildPositionRowFromBroker` / `buildHoldingRowFromBroker`), the SymbolPanel LTP chip, and the NAV chip in `NavTab` (stored `nav_daily` row of the current trading session).
- Not marked (by design): order-ticket price inputs (a number field must stay a clean number), underlying-spot rows (Payoff spot, Legs anchor row, Snapshot group rows: these are index/futures quotes, not position or holding row prices), and money totals (NavStrip / NavBreakdown P&L pills). `GET /api/auth/firm-nav` and `/api/nav/by-account` do not serialise `price_estimated` yet, so the NavStrip NAV pill and NavBreakdown grid cannot show it until the backend adds the field.
- Tests: `symbolStoreArbitration.test.js`, `priceEstimate.test.js`, `e2e/price_estimated_star.spec.js`.
