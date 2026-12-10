# Plan: Navbar currency selector with exchange-rate conversion (scoped MVP)

## Context

Operator wants a currency selector in the navbar, defaulting to Indian Rupee, letting the
operator switch (e.g. to $) and have displayed monetary values convert using an exchange
rate — explicitly framed as groundwork for the future ("this will help in future"), and
the operator asked that this reuse/extend the country-code backlog work rather than build
a disconnected system.

Investigation (read-only, this session) found the real scope is much larger than it looks,
and operator decisions were made on both open questions before finalizing this plan:

- **₹ is scattered, not centralized.** `frontend/src/lib/format.js`'s shared formatters
  (`priceFmt`, `aggFmt`/`pctFmt` — the same function object — `aggCompact`, `qtyFmt`) are
  deliberately symbol-free AND unit-agnostic: `aggCompact` formats Volume/OI as well as
  money, `pctFmt`/`aggFmt` are literally one function shared with every percentage display
  in the app. **Converting currency cannot hook into these without corrupting non-money
  displays.** Separately, ~55 frontend files hardcode a literal `₹` (inline template
  concatenation, local wrapper functions, column header text), including six-plus
  independently-written `_fmtInr`-style duplicate formatters (`NavTab.svelte`, two
  `strategies` route files, `admin/history`, the investor portal) that each diverge in
  formatting convention — not a single drop-in migration target.
- **422 backend-generated strings bake in ₹ at generation time** — Telegram/ntfy/email
  alerts, activity-log lines, AI market commentary. A frontend toggle structurally cannot
  reach these. **Operator decision: accept as a known limitation** — these stay in ₹
  regardless of the selected display currency, documented clearly, not fixed this round.
- **No existing exchange-rate source.** The only live rate-shaped data in the app is a
  tradable USDINR CDS futures tick (used for trading, never read as a conversion rate, and
  covers only one pair). A new fetch+cache mechanism is needed.
- **Operator decision: scoped MVP, not an app-wide pass.** Build the foundation (store,
  rate fetch, money-specific formatters, navbar dropdown) and convert the highest-visibility
  surfaces — NavStrip, MarketPulse Positions/Holdings grids, PerformancePage. The other ~50
  files with hardcoded ₹ are explicit future-round work, not attempted now.
- **Reuse/extend the country-code backlog, as the operator asked.** The currency selector
  is keyed by the SAME ISO-2 country-code vocabulary the backlog plan already established
  for `VisitorLog.country` and the future `BrokerAccount.country` (default `"IN"`) — a
  small `COUNTRY_CURRENCY` map (`{"IN": {code:"INR", symbol:"₹"}, "US": {code:"USD",
  symbol:"$"}}`) derives the currency from the selected country, rather than introducing a
  separate, unrelated "currency" identity concept. This needs no hard dependency on the
  backlog's own `backend/shared/exchanges.py` (not yet built — still pending `/impl` from
  the previously-approved plan), but is written so that work can adopt/extend this same map
  once Sprint 3 (country on the registry) lands, instead of the two staying disconnected.

## Design

### Backend — rate fetch + cache

New module `backend/shared/helpers/fx_rates.py` (follows the existing
`backend/shared/helpers/` convention): fetches a daily INR-based rate table from a free,
no-API-key public FX endpoint, cached in-process with a 24h TTL plus a DB-backed fallback
row (reuse the `settings` key-value table's existing convention — a single row keyed
`fx_rates_cache`, storing the fetched table + timestamp as JSON — simpler than building a
new table for display-only data). A cold/failed fetch falls back to the last cached value
if younger than 7 days; beyond that, the endpoint returns `rate: null` and the frontend
falls back to showing the raw INR value with a "rate unavailable" note rather than guessing.
This is explicitly display-only, never a trading input — no safety-critical gating needed.

New route: `GET /api/meta/fx-rates` → `{base: "INR", rates: {"USD": <rate>, ...}, as_of:
<iso>}`. The fetched table naturally includes more than just USD (most free FX APIs return
the full table) — store/expose all of it now, even though the frontend dropdown starts with
only INR + USD selectable, so adding a third currency later is a frontend-only change.

### Frontend — currency store, money-specific formatters, navbar dropdown

- **`frontend/src/lib/data/currencyStore.svelte.js`** (new) — reactive store, same
  localStorage-persisted-writable pattern `includeHoldings`/`executionMode` already use in
  `stores.js`. Holds `country` (ISO-2, default `"IN"`), derives `currency`/`symbol` from
  the `COUNTRY_CURRENCY` map, and holds the fetched rate table (loaded once on app mount via
  the new endpoint, refreshed every 24h).
- **New money-specific formatters** (new file, e.g. `frontend/src/lib/data/moneyFmt.js` —
  deliberately NOT added to `format.js`, since that module's existing exports are shared
  with non-money contexts per the investigation finding): `moneyFmt(value)`/
  `moneyCompact(value)` read the currency store reactively, convert via the cached rate, and
  prepend the correct symbol — wrapping the SAME decimal-rule logic `aggFmt`/`aggCompact`
  already encode (reuse, don't reimplement), just adding the conversion + symbol step on
  top.
- **Navbar dropdown** in `frontend/src/routes/(algo)/+layout.svelte` — mirrors the existing
  execution-mode pill pattern exactly (trigger pill + caret, `use:portal`-ed listbox,
  position from `getBoundingClientRect()`, Escape via the shared `layerStack.js`
  `pushLayer`/`popLayer`, one consolidated render shared by the desktop/mobile trigger
  elements — do not duplicate the portal, per that file's own documented historical bug).
  Scope caveat, documented not fixed: this navbar lives only in the `(algo)` route group, so
  `(public)` and the investor portal (`routes/investor/[token]/+page.svelte`, no shared
  layout) won't get the selector or the conversion this round.
- **ag-Grid gotcha, handled explicitly:** `valueFormatter` callbacks on money columns in
  `pulseColumns.js`/`PerformancePage.svelte`'s grids don't re-run automatically when the
  currency store changes (ag-Grid caches rendered cells outside Svelte's reactivity graph).
  The currency-store's own change handler must call `gridApi.refreshCells({force: true})`
  on every live grid instance when the selected currency changes.

### MVP migration scope (this round)

Convert the money-formatting call sites in: `PositionStrip.svelte`'s `fmtMoney` calls
(NavStrip P/M/H pills), `pulseColumns.js`'s money columns (`day_pnl`, `model_day_pnl`,
`pnl`, `inv_val`, `cur_val`, etc. — NOT `aggCompact`'s Volume/OI uses, which stay
unconverted/unit-agnostic), and `PerformancePage.svelte`'s money columns.

**Explicitly deferred to future rounds (documented in the plan, not silently dropped):**
`OptionsPayoff.svelte`'s own local `fmtMoney`/`fmtSpot`, `NavBreakdown.svelte`, order-ticket
surfaces, the six duplicate `_fmtInr` functions (`NavTab.svelte`, both `strategies` route
files, `admin/history`, investor portal), chart tooltips (`EquityCurve.svelte`,
`MultiPriceChart.svelte`), `LogPanel.svelte`'s raw inline `₹` literal, and
`derivativesMath.js`'s OTM-distance strings. All continue showing ₹/INR regardless of the
selected currency until a later round migrates them.

**Explicitly out of scope, permanently for now (operator-accepted limitation):** every
backend-generated alert/log/AI-commentary string (422 occurrences) — these are rendered
text generated server-side with ₹ baked in, and stay that way regardless of the frontend
selector.

## Agents

- **backend**: `backend/shared/helpers/fx_rates.py` (fetch + 2-tier cache) and the
  `GET /api/meta/fx-rates` route.
- **frontend**: `currencyStore.svelte.js`, the new money-specific formatter file, the
  navbar dropdown in `(algo)/+layout.svelte`, and the MVP migration (`PositionStrip.svelte`,
  `pulseColumns.js`'s money columns + the `refreshCells` wiring, `PerformancePage.svelte`'s
  money columns).
- **backend-test**: coverage for the fetch+cache (cold fetch, cached-hit, stale-fallback,
  fetch-failure-with-no-cache) and the route.
- **playwright**: a spec confirming (a) the navbar dropdown defaults to INR/₹, (b)
  switching to USD converts the NavStrip pills and the Positions/Holdings grid money columns
  using the mocked rate, (c) Volume/OI columns and percentage columns are UNCHANGED by the
  switch (the exact corruption risk the investigation flagged), (d) switching back to INR
  restores the original values exactly.
- **doc**: a dated CLAUDE.md entry documenting the scoped MVP, the deferred-files list, and
  the permanent backend-text limitation, so a future session doesn't assume "currency
  conversion" already covers the whole app.

## Tests

- pytest: yes
- svelte-check: yes
- playwright: yes

## Commit message

```
feat(currency): navbar currency selector (default INR) with exchange-rate conversion for NavStrip, Pulse Positions/Holdings, PerformancePage
```

## Done when

- Navbar shows a currency dropdown defaulting to INR/₹, switchable to USD/$.
- NavStrip, MarketPulse Positions/Holdings grid money columns, and PerformancePage's money
  columns convert correctly and reversibly; Volume/OI/percentage columns are provably
  unaffected.
- The deferred-files list and the backend-text limitation are documented in CLAUDE.md, not
  silently left unexplained.
- pytest, svelte-check, and playwright all green.
