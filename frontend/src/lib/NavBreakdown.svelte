<!--
  NavBreakdown — slot-specific per-account breakdown table.

  Switches columns based on `activeSlot` (P/M/C/H) so the popup
  immediately shows the data that matches the NavStrip pill value the
  operator just clicked:

    P — Day Market P&L (positionsDayPnlStore.total — matches NavStrip P:1) + Lifetime P&L (Σ pnl,
        2026-12-14: sourced from portfolioAggregates.livePositionsPnlByAccount, the SAME map the
        firm-wide P pill slot 2 total sums — no longer a locally re-derived reduce()) + Expiry P&L
        (lognormal projection; a trailing `*` on a row marks an account where this value is a raw-pnl
        fallback, not the real projection — see resolveExpiryPnlForAccount in nav.js)
        + Day Model P&L (PositionStrip's P pill slot 2, renamed 2026-12-02 from "Adjusted Market Change", then relabeled
        2026-12-03 from "Theoretical Day P&L", then from "Day Model P&L" 2026-12; per-account breakdown added 2026-12-03
        once the backend redesign made `model_day_pnl` a real per-row field — see docs/reference/nav-pnl.md's "Theoretical Day P&L
        redesigned" entry — summed per account, skipping unresolved rows, never zero-filled). This popup keeps the
        "Day" prefix (2026-12-08 operator decision) even though the compact NavStrip pill text dropped it.
    M — Available Margin + Total Margin (used + avail) + Available Cash (live_cash ?? cash —
        2026-12: folded into the M pill from the now-removed standalone NavStrip C pill, so
        this popup's M view shows the same "limits for buying options" figure)
    C — Live Cash (live_cash ?? cash) + Total Cash (+ long-option premium). Still used by
        dashboard's Capital tab, which mounts its own standalone C panel independent of
        NavStrip — unchanged by the 2026-12 NavStrip M/C fold above.
    H — Today MTM (holdingsDayPnlStore.byAccount) + Value (live ltp×qty) + Lifetime (Σ pnl)

  TOTAL row sums the same scoped accounts and matches the NavStrip pill
  value for that slot.

  Sources funds + positions + holdings from the module-level
  marketDataStores singletons. No extra fetch.

  Reused by:
    - dashboard NAV tab (algo dark palette)
    - any future surface that needs the per-account slot breakdown
-->
<script>
  import { onDestroy, untrack } from 'svelte';
  import { moneyCompact } from '$lib/data/moneyFmt';
  import { aggCompact } from '$lib/format';
  import { createGrid, ModuleRegistry, AllCommunityModule } from 'ag-grid-community';
  import { mkBaseGridOpts, syncGridRowHeightVar, NUMERIC_HDR, agAggFmt, agDirCellText, mkDirCellText, agPctFmt, liftMaxWidth } from '$lib/data/algoGridUtils.js';
  ModuleRegistry.registerModules([AllCommunityModule]);
  import { fundsStore, getFundsTotalRow, holdingsStore, positionsStore, pulseHoldingsStore } from '$lib/data/marketDataStores.svelte.js';
  import { positionsDayPnlStore } from '$lib/data/positionsDayPnlStore.svelte.js';
  import { holdingsDayPnlStore } from '$lib/data/holdingsDayPnlStore.svelte.js';
  import { accountDisplayOrder, sortAccountsBy } from '$lib/data/accountSort.js';
  import { acctStyleVars } from '$lib/account';
  import { exportRowsToCsv } from '$lib/utils/csvExport.js';
  import { connStatus } from '$lib/stores';
  import { POPUP_LABELS, P_CAPTION_BASE } from '$lib/data/pSlotLabels.js';
  import { modelDayPnlContribution, modelDayPnlHasGap, resolveExpiryPnlForAccount } from '$lib/data/nav.js';
  import { portfolioAggregates } from '$lib/data/portfolioStore.svelte.js';
  import { isOptionSymbol } from '$lib/data/derivativesMath.js';
  import { isFOExchange } from '$lib/data/exchangeSegment.js';
  import { liveCashOf, fundsRowUtilPct, fundsRowTotalMargin, totalForScope } from '$lib/data/fundsAggregate.js';
  /** @type {{
   *   accountFilter?: string[],
   *   activeSlot?: 'P'|'M'|'C'|'H',
   *   expiryByAcct?: Map<string, number>,
   * }} */
  let {
    // Empty = all accounts (no filter). When set, the table only
    // shows the picked accounts and the TOTAL row sums over the
    // filtered subset.
    accountFilter = /** @type {string[]} */ ([]),
    // When set, the table shows the data relevant to that NavStrip pill.
    activeSlot = /** @type {'P'|'M'|'C'|'H'} */ ('P'),
    // Per-account expiry P&L map — passed from PositionStrip (which has
    // access to symbolStore spots). NavBreakdown cannot compute this itself.
    expiryByAcct = /** @type {Map<string,number>} */ (new Map()),
  } = $props();

  /**
   * Public method — lets a parent component (e.g. dashboard CardControls
   * toolbar) trigger the CSV download without needing to own the data.
   * Usage: bind:this={ref} then ref?.downloadCsv?.()
   */
  export function downloadCsv() {
    _downloadCsv();
  }

  // Module-level store reads — bridged via $effect → $state so that
  // when a store goes null mid-fetch (revalidation), the prior snapshot
  // is kept rather than clearing the table. Null = loading/fetching;
  // [] = explicitly empty; [...data] = loaded.
  /** @type {any[]} */
  let _funds = $state(fundsStore.value ?? []);
  $effect(() => {
    const v = fundsStore.value;
    untrack(() => { if (v != null) _funds = v; });
  });
  /** @type {any[]} */
  let _positions = $state(positionsStore.value ?? []);
  $effect(() => {
    const v = positionsStore.value;
    untrack(() => { if (v != null) _positions = v; });
  });
  /** @type {any[]} */
  let _holdings = $state(holdingsStore.value ?? []);
  $effect(() => {
    const v = holdingsStore.value;
    untrack(() => { if (v != null) _holdings = v; });
  });
  /** @type {any[]} */
  let _pulseHoldings = $state(pulseHoldingsStore.value ?? []);
  $effect(() => {
    const v = pulseHoldingsStore.value;
    untrack(() => { if (v != null) _pulseHoldings = v; });
  });

  // ── Loading-state machine ────────────────────────────────────────────
  // Three explicit states so the operator never sees a silent perpetual
  // spinner:
  //   1. loading  — at least one store still in-flight (or never loaded).
  //                 After 10 s flip to "timed-out" so the operator can act.
  //   2. empty    — all three stores have completed (lastFetch > 0) with no
  //                 data. Show actionable "check broker connections" message.
  //   3. error    — at least one store surfaced an error. Show message + Retry.
  //   4. ready    — table renders.

  /** True while any of the three stores is actively fetching. */
  const _inFlight = $derived(
    positionsStore.loading || holdingsStore.loading || fundsStore.loading
  );

  /** True once all three stores have completed at least one successful fetch. */
  const _allLoaded = $derived(
    positionsStore.lastFetch > 0 &&
    holdingsStore.lastFetch  > 0 &&
    fundsStore.lastFetch     > 0
  );

  /** First fetch-error string across all three stores (null when clean). */
  const _anyError = $derived(
    positionsStore.error || holdingsStore.error || fundsStore.error || null
  );

  /** Flips to true >5 s into loading: show "retrying — network slow" hint. */
  let _slowLoad  = $state(false);
  /** 10-second hard timeout — flips to true when still loading after 10 s. */
  let _timedOut  = $state(false);
  /** @type {ReturnType<typeof setTimeout>|null} */
  let _slowHandle    = null;
  /** @type {ReturnType<typeof setTimeout>|null} */
  let _timeoutHandle = null;

  $effect(() => {
    // Read reactive deps inside the effect; write via untrack() so the writes
    // don't re-trigger the effect (avoids reactive churn on every store poll).
    const shouldArm = _inFlight && !_allLoaded;
    untrack(() => {
      if (shouldArm) {
        // Arm the slow-load hint (5 s) and hard timeout (10 s).
        if (!_slowHandle) {
          _slowHandle = setTimeout(() => { _slowLoad = true; }, 5_000);
        }
        if (!_timeoutHandle) {
          _timeoutHandle = setTimeout(() => { _timedOut = true; }, 10_000);
        }
      } else {
        // Loaded or errored — cancel both clocks.
        if (_slowHandle)    { clearTimeout(_slowHandle);    _slowHandle    = null; }
        if (_timeoutHandle) { clearTimeout(_timeoutHandle); _timeoutHandle = null; }
        // Identity-guarded writes: avoids churn when already at the resting value.
        if (_slowLoad)  _slowLoad  = false;
        if (_timedOut)  _timedOut  = false;
      }
    });
  });

  onDestroy(() => {
    if (_slowHandle)    clearTimeout(_slowHandle);
    if (_timeoutHandle) clearTimeout(_timeoutHandle);
  });

  /** Retry handler: `force` bypasses the failure backoff (an operator click is never skipped). */
  function _retry() {
    _timedOut = false;
    if (_timeoutHandle) { clearTimeout(_timeoutHandle); _timeoutHandle = null; }
    positionsStore.load({ fresh: true }, { force: true });
    holdingsStore.load({ fresh: true }, { force: true });
    fundsStore.load({ fresh: true }, { force: true });
  }

  // Canonical account display order map — $state so _allAccounts re-derives
  // when fetchBrokerOrder() resolves after cold load.
  let _navOrderMap = $state(/** @type {Record<string,number>} */ ({}));
  const _unsubNavOrder = accountDisplayOrder.subscribe(m => { _navOrderMap = m; });
  onDestroy(() => { _unsubNavOrder(); });

  // Bridge connStatus (Svelte writable store) into $state so $derived.by()
  // below can read it reactively. Do NOT use $derived reading a store directly
  // — it can stale-cache. $effect keeps the snapshot live.
  let _connStatusSnap = $state($connStatus);
  $effect(() => { _connStatusSnap = $connStatus; });

  // Page-wide account union — every account with data in any of the three
  // sources, plus every configured broker account from connStatus. Accounts
  // with no holdings/positions data (e.g. disconnected Dhan accounts) are
  // included so all slots show a row for every known account.
  const _allAccounts = $derived.by(() => {
    const set = new Set();
    for (const r of _funds)     if (r.account && r.account !== 'TOTAL') set.add(String(r.account));
    for (const r of _positions) if (r.account) set.add(String(r.account));
    for (const r of _holdings)  if (r.account) set.add(String(r.account));
    for (const a of (_connStatusSnap.accounts ?? [])) if (a) set.add(String(a));
    return sortAccountsBy([...set], _navOrderMap);
  });

  const _scopedAccounts = $derived.by(() => {
    if (!accountFilter || accountFilter.length === 0) return _allAccounts;
    const allow = new Set(accountFilter.map(String));
    return _allAccounts.filter(a => allow.has(a));
  });

  // ── P slot — per-account Day P&L + Lifetime P&L + Expiry P&L ────────
  // Primary source: expiryByAcct prop from PositionStrip (lognormal projection).
  // Fallback: sum p.pnl for derivative positions per account — covers the case
  // where lognormal spot price resolution hasn't fired yet (open positions with
  // no symbolStore snapshot at popup-open time).
  const _expiryFallback = $derived.by(() => {
    /** @type {Map<string, number>} */
    const m = new Map();
    for (const p of _positions) {
      if (!isFOExchange(p?.exchange)) continue;
      const acct = String(p?.account || '');
      if (!acct) continue;
      m.set(acct, (m.get(acct) ?? 0) + Number(p?.pnl ?? 0));
    }
    return m;
  });

  /** Sum only the finite numbers in `values` — never zero-fill a gapped
   *  leg. Returns `null` (not 0) when none of them resolved. Shared by
   *  `_pByAcct` (per-account) and `_pTotal` (across accounts) so both
   *  levels of the Day Model P&L breakdown use the identical
   *  missing-vs-zero rule. */
  function _sumResolved(values) {
    let total = null;
    for (const v of values) {
      if (typeof v === 'number' && Number.isFinite(v)) total = (total ?? 0) + v;
    }
    return total;
  }

  const _pByAcct = $derived.by(() => {
    return _scopedAccounts.map(acct => {
      const acctKey     = acct.toUpperCase();
      const rows        = _positions.filter(p => String(p.account) === acct);
      const dayPnl      = positionsDayPnlStore.byAccount[acctKey] ?? 0;
      // 2026-12-14 consolidation: was `rows.reduce((s, p) => s + Number(p.pnl
      // ?? 0), 0)` — an independent re-derivation from this popup's own
      // filtered row subset. Now reads `portfolioAggregates.
      // livePositionsPnlByAccount` — the SAME map `dayPnl` above already
      // reads a sibling of (`positionsDayPnlStore.byAccount`) — so this
      // figure can never silently drift from the firm-wide P pill slot 2
      // total (`portfolioAggregates.livePositionsPnl`), which sums from the
      // identical map.
      const lifetimePnl = portfolioAggregates.livePositionsPnlByAccount?.[acctKey] ?? 0;
      // Expiry P&L — authoritative lognormal projection (`expiryByAcct`
      // prop) with a raw-pnl fallback (`_expiryFallback`) for an account
      // where the projection hasn't resolved yet. `isFallback` drives the
      // trailing `*` marker in the grid below (2026-12-14 fix) — this
      // value is the SAME real-money-substitution risk class already
      // flagged for `baselineGapDayPnlSubstitute`, so a viewer must be
      // able to tell it's an estimate, not the real projection.
      const { value: expiryPnl, isFallback: expiryIsFallback } =
        resolveExpiryPnlForAccount(acct, expiryByAcct, _expiryFallback);
      // Day Model P&L per account (2026-12-03, operator: "the
      // position group popup window does not show 2nd slot breakup in
      // the grid") — `model_day_pnl` is now a PER-ROW field
      // (backend/api/schemas.py:PositionRow, computed fresh per request
      // from the durable daily_book baseline — see docs/reference/nav-pnl.md's
      // "Theoretical Day P&L redesigned" entry), so a real per-account
      // breakdown is now possible.
      //
      // `modelDayPnlContribution` (nav.js), not the raw per-row field read
      // directly, so this popup's per-account/TOTAL figure stays IDENTICAL
      // to the NavStrip pill's own `sumModelDayPnl()` — including the
      // 2026-12-03 F&O-scoped actual-Day-P&L fallback for a row with no
      // resolved model baseline yet. Reading that field directly here
      // would silently diverge the popup from the pill it's meant to explain.
      const modelDayPnl = _sumResolved(rows.map(p => modelDayPnlContribution(p)));
      const modelDayPnlGap = modelDayPnlHasGap(rows);
      return { account: acct, dayPnl, lifetimePnl, expiryPnl, expiryIsFallback, modelDayPnl, modelDayPnlGap };
    });
  });

  const _pTotal = $derived.by(() => ({
    // positionsDayPnlStore.total is the SSOT for NavStrip P:1 day P&L (pulse-authoritative
    // when MarketPulse is mounted, SSE-throttled otherwise). Reading it here keeps
    // the TOTAL row in sync with NavStrip P:1 regardless of which path wrote it.
    // NOTE: positionsDayPnlStore.total is a global total — it does NOT scope to
    // accountFilter. If this component is ever rendered with a non-empty accountFilter,
    // the TOTAL dayPnl will reflect all accounts, not just the filtered subset.
    // Per-account rows use positionsDayPnlStore.byAccount (live-LTP-aware). This
    // is acceptable for the current NavStrip use-case (no filter) but would need a
    // filtered variant if a filtered NavBreakdown needs strict TOTAL consistency.
    dayPnl:      positionsDayPnlStore.total,
    lifetimePnl: _pByAcct.reduce((s, r) => s + r.lifetimePnl, 0),
    expiryPnl:   _pByAcct.reduce((s, r) => s + (r.expiryPnl ?? 0), 0),
    // True when ANY contributing account's Expiry P&L used the raw-pnl
    // fallback — the TOTAL figure is then partially an estimate, so the
    // grid's trailing `*` marker applies to the TOTAL row too.
    expiryIsFallback: _pByAcct.some(r => r.expiryIsFallback),
    modelDayPnl: _sumResolved(_pByAcct.map(r => r.modelDayPnl)),
    // 2026-12-16: any open unresolved F&O leg stood in at its actual Day P&L.
    modelDayPnlGap: _pByAcct.some(r => r.modelDayPnlGap),
  }));

  // ── M slot — per-account Avail Margin + Used Margin + Total Margin +
  //    Available Cash (2026-12: folded in from the now-removed standalone
  //    NavStrip C pill — "limits for buying options"). `liveCash` here
  //    reuses the EXACT same live_cash-with-cash-fallback rule as the C
  //    slot's own `_cByAcct` below, so the two can never silently diverge. ──
  //
  // 2026-12 Wave 2 Fix 8/9: `liveCash` and `utilPct` now call the shared
  // fundsAggregate.js helpers (`liveCashOf`/`fundsRowUtilPct`) instead of
  // each hand-copying the formula locally. `utilPct` is now the ×100
  // SCALE (was a 0-1 fraction) — see `fundsRowUtilPct`'s own doc for why
  // this is also a real display-bug fix: the grid column below renders
  // this value through `agPctFmt`, which does no internal ×100 scaling,
  // so the old 0-1 fraction rendered as the literal text "0.42%" on
  // screen for a genuine 42% utilisation.
  const _mByAcct = $derived.by(() => {
    return _scopedAccounts.map(acct => {
      const f = _funds.find(x => String(x.account) === acct);
      const availMargin = Number(f?.avail_margin ?? 0);
      const usedMargin  = Number(f?.used_margin  ?? 0);
      const totalMargin = fundsRowTotalMargin(f);
      const utilPct     = fundsRowUtilPct(f);
      const liveCash    = liveCashOf(f);
      return { account: acct, availMargin, usedMargin, totalMargin, utilPct, liveCash };
    });
  });

  const _mTotal = $derived.by(() => {
    const t = totalForScope(getFundsTotalRow(), _funds, _scopedAccounts); // #76: backend TOTAL when in scope
    const availMargin = Number(t?.avail_margin ?? _mByAcct.reduce((s, r) => s + r.availMargin, 0));
    const usedMargin  = Number(t?.used_margin  ?? _mByAcct.reduce((s, r) => s + r.usedMargin, 0));
    const totalMargin = availMargin + usedMargin;
    const utilPct     = fundsRowUtilPct({ avail_margin: availMargin, used_margin: usedMargin });
    const liveCash    = _mByAcct.reduce((s, r) => s + r.liveCash, 0);
    return { availMargin, usedMargin, totalMargin, utilPct, liveCash };
  });

  // ── C slot — per-account Live Cash + Collateral + Total Cash ─────────
  // Total Cash = live_cash + long-option premium paid
  // Collateral = broker-reported pledged-stock collateral from funds row
  //
  // 2026-12 Wave 2 Fix 3/8: `liveCash` reads the shared `liveCashOf`
  // (fundsAggregate.js) helper, same as the M slot above. `optPremium`
  // reads `portfolioAggregates.longOptionsCashPaidByAccount`
  // (portfolioStore.svelte.js) instead of a local filter/reduce — the
  // local version used a bare `endsWith('CE')||endsWith('PE')` check
  // with no digit anchor, so a plain equity ticker ending in those
  // letters (confirmed real example: PRINCEPIPE) was miscounted as
  // option premium. The store's version uses the shared, digit-anchored
  // `isOptionSymbol` classifier (imported above, no longer used directly
  // here — kept imported for the fallback branch below only).
  const _cByAcct = $derived.by(() => {
    return _scopedAccounts.map(acct => {
      const f = _funds.find(x => String(x.account) === acct);
      const liveCash   = liveCashOf(f);
      const collateral = Number(f?.collateral ?? 0);
      const optPremium = portfolioAggregates.longOptionsCashPaidByAccount?.[acct.toUpperCase()]
        // Fallback for a pre-load/degraded window where the store map
        // hasn't resolved yet — mirrors the store's own exact formula so
        // the two never disagree once the map does land.
        ?? _positions
          .filter(p =>
            String(p.account) === acct &&
            Number(p.quantity ?? 0) > 0 &&
            isOptionSymbol(p.tradingsymbol)
          )
          .reduce((s, p) => s + Number(p.average_price ?? 0) * Number(p.quantity ?? 0), 0);
      const totalCash = liveCash + optPremium;
      return { account: acct, liveCash, collateral, totalCash };
    });
  });

  const _cTotal = $derived.by(() => ({
    liveCash:   _cByAcct.reduce((s, r) => s + r.liveCash, 0),
    collateral: Number(totalForScope(getFundsTotalRow(), _funds, _scopedAccounts)?.collateral ?? _cByAcct.reduce((s, r) => s + r.collateral, 0)),
    totalCash:  _cByAcct.reduce((s, r) => s + r.totalCash, 0),
  }));

  // ── H slot — per-account Today MTM + Value + Lifetime from holdings ──
  // todayMtm: holdingsDayPnlStore.byAccount — SSOT matching NavStrip H:1 (pulseHoldingsStore
  //   rows, live ltp×close formula, pulse-overridable by MarketPulse).
  // value: portfolioAggregates.liveHoldingsValueByAccount (portfolioStore.svelte.js)
  //   — the SAME three-tier fallback chain (ltp×qty -> last_price×qty ->
  //   cur_val) PositionStrip's own `_liveHoldingsValue` uses.
  // lifetimePnl: portfolioAggregates.liveHoldingsTotalByAccount — the SAME
  //   live-tick (liveHold−avg)×qty figure feeding the NavStrip H pill
  //   itself, not a raw re-sum of `h.pnl`.
  //
  // 2026-12 Wave 2 Fix 4/5: before this, `value` was a local two-tier
  // chain (ltp×qty -> cur_val, SKIPPING the last_price middle tier —
  // reopening the documented "cur_val=inv_val trap"), and `lifetimePnl`
  // summed raw, un-ticked `h.pnl` — so this popup could show a DIFFERENT
  // number than the NavStrip pill it exists to explain, between polls.
  // `value` now has NO local fallback at all: store value, else null.
  const _hByAcct = $derived.by(() => {
    return _scopedAccounts.map(acct => {
      const key  = acct.toUpperCase();
      const rows = _pulseHoldings.filter(h => String(h.account) === acct);
      const todayMtm = holdingsDayPnlStore.byAccount[key] ?? 0;
      // The store's per-account value is the ONLY source — no local
      // ltp x qty / cur_val re-derivation. Unresolved (degraded / pre-load)
      // is null -> rendered as an em-dash, never a locally invented figure.
      const value = portfolioAggregates.liveHoldingsValueByAccount?.[key] ?? null;
      const lifetimePnl = portfolioAggregates.liveHoldingsTotalByAccount?.[key]
        ?? rows.reduce((s, h) => s + Number(h.pnl ?? 0), 0);
      return { account: acct, todayMtm, value, lifetimePnl };
    });
  });

  const _hTotal = $derived.by(() => ({
    // TOTAL todayMtm from SSOT — matches NavStrip dispHoldingsToday exactly.
    todayMtm:    holdingsDayPnlStore.byAccount['TOTAL'] ?? _hByAcct.reduce((s, r) => s + r.todayMtm, 0),
    value:       _sumResolved(_hByAcct.map(r => r.value)),
    lifetimePnl: _hByAcct.reduce((s, r) => s + r.lifetimePnl, 0),
  }));

  // ── _hasData — slot-aware gate ───────────────────────────────────────
  const _hasData = $derived.by(() => {
    if (activeSlot === 'P') return _pByAcct.length > 0;
    if (activeSlot === 'M') return _mByAcct.length > 0;
    if (activeSlot === 'C') return _cByAcct.length > 0;
    if (activeSlot === 'H') return _hByAcct.length > 0;
    return false;
  });

  function _cls(v) {
    if (v == null || !Number.isFinite(v)) return 'nav-zero';
    if (v > 0) return 'nav-up';
    if (v < 0) return 'nav-down';
    return 'nav-zero';
  }
  function _fmt(v) {
    if (v == null || !Number.isFinite(v)) return '—';
    return moneyCompact(v, { bare: true });
  }

  // ── Account colour helper ────────────────────────────────────────────
  // Delegates to the shared `$lib/account.js` palette + rank-based
  // colour assignment so every account resolves to the same colour in
  // every table that shows it (BrokerHealthBadge, MarketPulse,
  // derivatives, PerformancePage). Previously this file duplicated an
  // 8-hue palette that had drifted from account.js's 7-hue one.

  /** cellStyle injecting --acct-color for the account column (A2:
   *  shared name — see app.css's .ag-theme-algo .ag-col-acct rule). */
  function _acctCellStyle(p) {
    return acctStyleVars(p.data?.account);
  }

  // A6 (2026-09 audit, extended to the H slot in a follow-up commit):
  // genuine P&L columns need red-for-negative (matches PositionStrip's
  // .ps-neg/.ps-neg-dim), not the agDirCellText default amber. Module-
  // level so cellClass stays a stable function reference (not recreated
  // per render) — same convention as _acctCellStyle above. Used by:
  //   P slot — day_pnl, lifetime (Expiry P&L excluded — PositionStrip's
  //            own Expiry pill, .ps-exp, is flat amber regardless of
  //            sign; that column's call-site is left on plain agDirCellText)
  //   H slot — todayMtm, lifetime (value excluded — PositionStrip's own
  //            Value slot, .ps-cash, is a non-directional magnitude with
  //            no loss semantic; same "flat exception" role as Expiry,
  //            left on plain agDirCellText)
  // M slot (margin) and C slot (cash) are NOT included — investigated
  // during A6 but out of scope; PositionStrip's own M/C pills also use
  // .ps-neg for negative, so the same inconsistency likely exists there
  // too, flagged for a future pass pending explicit operator sign-off.
  const _pnlLossRed = mkDirCellText({ lossRed: true });


  // ── ag-Grid containers and instances ─────────────────────────────────
  /** @type {HTMLElement|null} */
  let _pEl = $state(null);
  /** @type {HTMLElement|null} */
  let _mEl = $state(null);
  /** @type {HTMLElement|null} */
  let _cEl = $state(null);
  /** @type {HTMLElement|null} */
  let _hEl = $state(null);
  // Bumped after any lazy grid creation. The grid instances below are plain
  // (non-reactive) lets, so without this the row-data effects would not re-run
  // once a grid is created AFTER the data last changed (static data => the
  // grid stayed on "No Rows To Show" until the next poll changed a value).
  let _gridTick = $state(0);
  /** @type {import('ag-grid-community').GridApi|null} */
  let _pGrid = null;
  /** @type {import('ag-grid-community').GridApi|null} */
  let _mGrid = null;
  /** @type {import('ag-grid-community').GridApi|null} */
  let _cGrid = null;
  /** @type {import('ag-grid-community').GridApi|null} */
  let _hGrid = null;

  // Account width 90/70/110 (was 60/48/74) — normalized 2026-11-29 to the
  // canonical algo-page "Account" column, matching BrokerHealthBadge,
  // pulseColumns.js's mkAcctColTrailing/mkPosSummaryCols/mkHoldSummaryCols/
  // mkFundsCols, and admin/history's Tradebook/Ledger Account columns.
  // Width-only — decoration (ag-col-acct stripe/tint) is unchanged.
  // Column order (2026-12-04, operator): "that columns should appear in
  // position slot order in navstrip" — matches PositionStrip's own P
  // pill left-to-right order exactly: Day Market P&L -> Day Model P&L ->
  // P&L (lifetime) -> Expiry P&L. Header wording unified with the caption
  // and CSV export below (2026-12). Operator decision (2026-12-08): this
  // popup keeps the explicit "Day" prefix even though the compact NavStrip
  // pill text dropped it — the pill stays short for space, the popup
  // stays explicit for clarity.
  const _pCols = [
    { field: 'account',  headerName: 'Account',   width: 90, minWidth: 70, maxWidth: 110,
      cellClass: 'ag-col-fill ag-col-acct', cellStyle: _acctCellStyle },
    { field: 'day_pnl',  headerName: POPUP_LABELS.market,   minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: _pnlLossRed, valueFormatter: agAggFmt },
    { field: 'model', headerName: POPUP_LABELS.model, minWidth: 72, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: _pnlLossRed,
      valueFormatter: (p) => {
        const txt = agAggFmt(p);
        return (txt !== '—' && p.data?.modelGap) ? `${txt}*` : txt;
      },
      headerTooltip: 'Model P&L — F&O only. Closed legs count at their realised P&L. A trailing * marks an account with an open leg that has no model value yet (its actual Day P&L is included instead).' },
    { field: 'lifetime', headerName: 'P&L',         minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: _pnlLossRed, valueFormatter: agAggFmt },
    // 2026-12-14 fix: a trailing `*` (same substituted-value convention as
    // moneyFmt.js's "rate unavailable" marker) is appended to the formatted
    // text — never into `p.value` itself, so `agDirCellText`'s sign-based
    // colouring (which reads `p.value`, not the formatted text) is
    // unaffected — whenever this row's Expiry P&L is the raw-pnl fallback
    // rather than the real lognormal projection (`expiryIsFallback`, set
    // in `_pByAcct`/`_pTotal` via `resolveExpiryPnlForAccount`, nav.js).
    { field: 'expiry',   headerName: POPUP_LABELS.expiry, minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: agDirCellText,
      valueFormatter: (p) => {
        const txt = agAggFmt(p);
        return (txt !== '—' && p.data?.expiryIsFallback) ? `${txt}*` : txt;
      },
      headerTooltip: 'Expiry P&L — lognormal projection. A trailing * marks an account where the projection hasn\'t resolved yet; the value shown is that account\'s raw lifetime P&L instead.' },
  ];

  const _mCols = [
    { field: 'account',     headerName: 'Account',    width: 90, minWidth: 70, maxWidth: 110,
      cellClass: 'ag-col-fill ag-col-acct', cellStyle: _acctCellStyle },
    { field: 'usedMargin',  headerName: 'Used',        minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: agDirCellText, valueFormatter: agAggFmt },
    { field: 'availMargin', headerName: 'Avail',       minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: agDirCellText, valueFormatter: agAggFmt },
    { field: 'totalMargin', headerName: 'Total',       minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: agDirCellText, valueFormatter: agAggFmt },
    { field: 'utilPct',     headerName: 'Util %',      minWidth: 52, flex: 0.8,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: agDirCellText, valueFormatter: agPctFmt },
    // Available Cash — 2026-12, folded in from the now-removed standalone
    // NavStrip C pill. Short header + tighter minWidth (vs. the 64 used by
    // the other money columns) so a 6th column fits mobile-portrait
    // (~344px popup) with the least horizontal scroll possible; the grid
    // still scrolls on the narrowest phones, same as other dense ag-Grid
    // tables in this app.
    { field: 'liveCash',    headerName: 'Cash',        minWidth: 56, flex: 0.9,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: agDirCellText, valueFormatter: agAggFmt },
  ];

  const _cCols = [
    { field: 'account',    headerName: 'Account',     width: 90, minWidth: 70, maxWidth: 110,
      cellClass: 'ag-col-fill ag-col-acct', cellStyle: _acctCellStyle },
    { field: 'liveCash',   headerName: 'Live Cash',   minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: agDirCellText, valueFormatter: agAggFmt },
    { field: 'collateral', headerName: 'Collateral',  minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: agDirCellText, valueFormatter: agAggFmt },
    { field: 'totalCash',  headerName: 'Total Cash',  minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: agDirCellText, valueFormatter: agAggFmt },
  ];

  const _hCols = [
    { field: 'account',   headerName: 'Account',     width: 90, minWidth: 70, maxWidth: 110,
      cellClass: 'ag-col-fill ag-col-acct', cellStyle: _acctCellStyle },
    { field: 'todayMtm',  headerName: 'Today MTM',   minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: _pnlLossRed, valueFormatter: agAggFmt },
    // 'value' (broker-reported current market value) is PositionStrip's H
    // slot 2 — rendered with the fixed non-directional `.ps-cash` sky-blue
    // class there (_liveHoldingsValue), NOT ps-pos/ps-neg. It's a
    // magnitude, not a P&L, so it has no "loss" semantic to correct —
    // this is the H-slot's equivalent of the P-slot's Expiry exception;
    // left on plain agDirCellText, untouched (A6 follow-up, 2026-09).
    { field: 'value',     headerName: 'Value',        minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: agDirCellText, valueFormatter: agAggFmt },
    { field: 'lifetime',  headerName: 'P&L',          minWidth: 64, flex: 1,
      type: 'numericColumn', headerClass: NUMERIC_HDR,
      cellClass: _pnlLossRed, valueFormatter: agAggFmt },
  ];

  // Grid creation — lazy, one per slot.
  $effect(() => {
    if (activeSlot !== 'P' || !_pEl || _pGrid) return;
    _pGrid = createGrid(_pEl, { ...mkBaseGridOpts(), columnDefs: liftMaxWidth(_pCols), rowData: [], domLayout: 'autoHeight', getRowClass: p => p.data?.account === 'TOTAL' ? 'totals-row' : '' });
    syncGridRowHeightVar(_pEl, _pGrid);
    untrack(() => { _gridTick++; });
  });
  $effect(() => {
    if (activeSlot !== 'M' || !_mEl || _mGrid) return;
    _mGrid = createGrid(_mEl, { ...mkBaseGridOpts(), columnDefs: liftMaxWidth(_mCols), rowData: [], domLayout: 'autoHeight', getRowClass: p => p.data?.account === 'TOTAL' ? 'totals-row' : '' });
    syncGridRowHeightVar(_mEl, _mGrid);
    untrack(() => { _gridTick++; });
  });
  $effect(() => {
    if (activeSlot !== 'C' || !_cEl || _cGrid) return;
    _cGrid = createGrid(_cEl, { ...mkBaseGridOpts(), columnDefs: liftMaxWidth(_cCols), rowData: [], domLayout: 'autoHeight', getRowClass: p => p.data?.account === 'TOTAL' ? 'totals-row' : '' });
    syncGridRowHeightVar(_cEl, _cGrid);
    untrack(() => { _gridTick++; });
  });
  $effect(() => {
    if (activeSlot !== 'H' || !_hEl || _hGrid) return;
    _hGrid = createGrid(_hEl, { ...mkBaseGridOpts(), columnDefs: liftMaxWidth(_hCols), rowData: [], domLayout: 'autoHeight', getRowClass: p => p.data?.account === 'TOTAL' ? 'totals-row' : '' });
    syncGridRowHeightVar(_hEl, _hGrid);
    untrack(() => { _gridTick++; });
  });

  // Row-data updates.
  $effect(() => {
    void _gridTick;
    if (!_pGrid) return;
    _pGrid.setGridOption('rowData', _pByAcct.map(r => ({
      account: r.account, day_pnl: r.dayPnl, lifetime: r.lifetimePnl, expiry: r.expiryPnl,
      model: r.modelDayPnl, modelGap: r.modelDayPnlGap, expiryIsFallback: r.expiryIsFallback,
    })));
    _pGrid.setGridOption('pinnedBottomRowData', [{
      account: 'TOTAL', day_pnl: _pTotal.dayPnl,
      lifetime: _pTotal.lifetimePnl, expiry: _pTotal.expiryPnl,
      model: _pTotal.modelDayPnl, modelGap: _pTotal.modelDayPnlGap, expiryIsFallback: _pTotal.expiryIsFallback,
    }]);
  });
  $effect(() => {
    void _gridTick;
    if (!_mGrid) return;
    _mGrid.setGridOption('rowData', _mByAcct.map(r => ({
      account: r.account, usedMargin: r.usedMargin, availMargin: r.availMargin,
      totalMargin: r.totalMargin, utilPct: r.utilPct, liveCash: r.liveCash,
    })));
    _mGrid.setGridOption('pinnedBottomRowData', [{
      account: 'TOTAL', usedMargin: _mTotal.usedMargin, availMargin: _mTotal.availMargin,
      totalMargin: _mTotal.totalMargin, utilPct: _mTotal.utilPct, liveCash: _mTotal.liveCash,
    }]);
  });
  $effect(() => {
    void _gridTick;
    if (!_cGrid) return;
    _cGrid.setGridOption('rowData', _cByAcct.map(r => ({
      account: r.account, liveCash: r.liveCash, collateral: r.collateral, totalCash: r.totalCash,
    })));
    _cGrid.setGridOption('pinnedBottomRowData', [{
      account: 'TOTAL', liveCash: _cTotal.liveCash,
      collateral: _cTotal.collateral, totalCash: _cTotal.totalCash,
    }]);
  });
  $effect(() => {
    void _gridTick;
    if (!_hGrid) return;
    _hGrid.setGridOption('rowData', _hByAcct.map(r => ({
      account: r.account, todayMtm: r.todayMtm, value: r.value, lifetime: r.lifetimePnl,
    })));
    _hGrid.setGridOption('pinnedBottomRowData', [{
      account: 'TOTAL', todayMtm: _hTotal.todayMtm,
      value: _hTotal.value, lifetime: _hTotal.lifetimePnl,
    }]);
  });

  /** Caption text per slot. */
  const _caption = $derived.by(() => {
    if (activeSlot === 'P') {
      // 2026-12-02 (operator): the popup opened by the P pill must also
      // reference "Model P&L" (PositionStrip slot 2, renamed
      // from "Adjusted Market Change", then relabeled from "Theoretical
      // Day P&L" 2026-12-03, then from "Day Model P&L" 2026-12). Originally
      // a portfolio-wide-only scalar with no per-account breakdown,
      // surfaced only in this caption — superseded 2026-12-03 (operator:
      // "the position group popup window does not show 2nd slot breakup
      // in the grid") once the backend redesign made `model_day_pnl` a
      // real per-row field: it is now its own grid column
      // (`_pByAcct.modelDayPnl`) too, so the caption documents the formula
      // rather than a figure the grid itself now shows.
      // Order unified with the grid (2026-12 audit) — Day Market P&L ->
      // Day Model P&L -> P&L (lifetime) -> Expiry P&L, matching `_pCols`'
      // own order above and NavStrip's own P:1->P:2->P:3->P:4 sequence;
      // previously this caption listed Model P&L last, disagreeing with
      // both. Operator decision (2026-12-08): the popup keeps the
      // explicit "Day" prefix the compact NavStrip pill dropped.
      // 2026-12-14 fix: on mobile, hover tooltips (the grid column's own
      // headerTooltip) don't work on touch, so the `*` marker's meaning
      // is also spelled out here — visible without hovering — but only
      // when the marker is actually showing on-screen for THIS render
      // (`_pTotal.expiryIsFallback`), so the caption doesn't reference a
      // symbol that isn't present when every account's Expiry P&L is the
      // real projection.
      const base = P_CAPTION_BASE;
      const notes = [];
      if (_pTotal.expiryIsFallback) notes.push('* = projection unresolved for that account; raw lifetime P&L shown instead');
      if (_pTotal.modelDayPnlGap) notes.push('Model P&L * = an open leg has no model value yet; its actual Day P&L is included');
      return notes.length ? `${base} — ${notes.join('; ')}` : base;
    }
    if (activeSlot === 'M') return 'Available = Total − used margin | Total = used + available | Cash = live deployable cash (buying power)';
    if (activeSlot === 'C') return 'Cash Avail (CA) = live deployable cash | Total = CA + long option premiums';
    if (activeSlot === 'H') return 'Today MTM | Current Value | P&L';
    return '';
  });

  /** Export the currently visible slot's data to CSV. */
  function _downloadCsv() {
    if (activeSlot === 'P') {
      const rows = [
        ..._pByAcct,
        { account: 'TOTAL', dayPnl: _pTotal.dayPnl, lifetimePnl: _pTotal.lifetimePnl,
          expiryPnl: _pTotal.expiryPnl, modelDayPnl: _pTotal.modelDayPnl },
      ];
      // Column order matches PositionStrip's own P pill order (see the
      // _pCols comment above): Day Market P&L -> Day Model P&L -> P&L ->
      // Expiry P&L. Header text unified with the grid + caption (2026-12;
      // "Day" prefix restored 2026-12-08 per operator decision — the
      // compact NavStrip pill stays short, this popup stays explicit).
      exportRowsToCsv(rows, [
        { header: 'Account',      key: 'account' },
        { header: POPUP_LABELS.market, key: 'dayPnl',      format: (v) => v == null ? '' : String(v) },
        { header: POPUP_LABELS.model, key: 'modelDayPnl', format: (v) => v == null ? '' : String(v) },
        { header: 'P&L',          key: 'lifetimePnl', format: (v) => v == null ? '' : String(v) },
        { header: POPUP_LABELS.expiry, key: 'expiryPnl',   format: (v) => v == null ? '' : String(v) },
      ], 'nav-p-breakdown.csv');
    } else if (activeSlot === 'M') {
      const rows = [
        ..._mByAcct,
        { account: 'TOTAL', availMargin: _mTotal.availMargin, usedMargin: _mTotal.usedMargin, totalMargin: _mTotal.totalMargin, utilPct: _mTotal.utilPct, liveCash: _mTotal.liveCash },
      ];
      exportRowsToCsv(rows, [
        { header: 'Account',      key: 'account' },
        { header: 'Avail Margin', key: 'availMargin', format: (v) => v == null ? '' : String(v) },
        { header: 'Used Margin',  key: 'usedMargin',  format: (v) => v == null ? '' : String(v) },
        { header: 'Total Margin', key: 'totalMargin', format: (v) => v == null ? '' : String(v) },
        // 2026-12 Wave 2 Fix 9: `utilPct` is now ×100 already (fundsRowUtilPct),
        // so this no longer multiplies by 100 a second time — the old
        // `Math.round(v * 100)` would have rendered a genuine 42% row as
        // "4200%" in the CSV once the grid-side scale was fixed.
        { header: 'Util %',       key: 'utilPct',     format: (v) => v == null ? '' : `${Math.round(v)}%` },
        { header: 'Available Cash', key: 'liveCash',  format: (v) => v == null ? '' : String(v) },
      ], 'nav-m-breakdown.csv');
    } else if (activeSlot === 'C') {
      const rows = [
        ..._cByAcct,
        { account: 'TOTAL', liveCash: _cTotal.liveCash, collateral: _cTotal.collateral, totalCash: _cTotal.totalCash },
      ];
      exportRowsToCsv(rows, [
        { header: 'Account',     key: 'account' },
        { header: 'Live Cash',   key: 'liveCash',   format: (v) => v == null ? '' : String(v) },
        { header: 'Collateral',  key: 'collateral', format: (v) => v == null ? '' : String(v) },
        { header: 'Total Cash',  key: 'totalCash',  format: (v) => v == null ? '' : String(v) },
      ], 'nav-c-breakdown.csv');
    } else if (activeSlot === 'H') {
      const rows = [
        ..._hByAcct,
        { account: 'TOTAL', todayMtm: _hTotal.todayMtm, value: _hTotal.value, lifetimePnl: _hTotal.lifetimePnl },
      ];
      exportRowsToCsv(rows, [
        { header: 'Account',      key: 'account' },
        { header: 'Today MTM',    key: 'todayMtm',    format: (v) => v == null ? '' : String(v) },
        { header: 'Value',        key: 'value',        format: (v) => v == null ? '' : String(v) },
        { header: 'P&L',          key: 'lifetimePnl', format: (v) => v == null ? '' : String(v) },
      ], 'nav-h-breakdown.csv');
    }
  }
</script>

{#if _hasData}
  <div class="nav-bd-wrap">
    {#if activeSlot === 'P'}<div bind:this={_pEl} data-colw="navstrip.pnl" class="ag-theme-quartz ag-theme-algo nav-bd-ag"></div>{/if}
    {#if activeSlot === 'M'}<div bind:this={_mEl} data-colw="navstrip.margin" class="ag-theme-quartz ag-theme-algo nav-bd-ag"></div>{/if}
    {#if activeSlot === 'C'}<div bind:this={_cEl} data-colw="navstrip.cash" class="ag-theme-quartz ag-theme-algo nav-bd-ag"></div>{/if}
    {#if activeSlot === 'H'}<div bind:this={_hEl} data-colw="navstrip.holdings" class="ag-theme-quartz ag-theme-algo nav-bd-ag"></div>{/if}
    <!-- Caption — slot-specific formula footnote so the operator
         glances and knows what each column means without hovering. -->
    <div class="nav-bd-caption">
      <span>{_caption}</span>
    </div>
  </div>
{:else if _anyError && !_inFlight}
  <!-- State 3: fetch error — at least one store returned an error. -->
  <div class="nav-bd-wrap">
    <div class="nav-bd-empty nav-bd-error" role="alert" data-testid="nav-bd-error">
      <span class="nav-bd-status-icon" aria-hidden="true">⚠</span>
      <span class="nav-bd-status-text">NAV data unavailable — {_anyError}</span>
      <button class="nav-bd-retry" onclick={_retry}>Retry</button>
    </div>
  </div>
{:else if _timedOut}
  <!-- State 1b: hard timeout (>10 s) while loading. -->
  <div class="nav-bd-wrap">
    <div class="nav-bd-empty nav-bd-warn" role="alert" data-testid="nav-bd-timeout">
      <span class="nav-bd-status-icon" aria-hidden="true">⏳</span>
      <span class="nav-bd-status-text">Fetch timed out — click Retry</span>
      <button class="nav-bd-retry" onclick={_retry}>Retry</button>
    </div>
  </div>
{:else if _allLoaded}
  <!-- State 2: loaded successfully but no data (empty broker accounts?). -->
  <div class="nav-bd-wrap">
    <div class="nav-bd-empty nav-bd-hint" data-testid="nav-bd-empty">
      <span class="nav-bd-status-icon" aria-hidden="true">—</span>
      <span class="nav-bd-status-text">No NAV data — check
        <a class="nav-bd-link" href="/admin/brokers">broker connections</a>
      </span>
    </div>
  </div>
{:else}
  <!-- State 1a: loading (in-flight or stores not yet started). -->
  <div class="nav-bd-wrap">
    <div class="nav-bd-empty" data-testid="nav-bd-loading">
      Loading NAV breakdown…{_slowLoad ? ' (retrying — network slow)' : ''}
    </div>
  </div>
{/if}

<style>
  .nav-bd-wrap {
    display: flex;
    flex-direction: column;
    gap: 0;
    padding: 0;
    /* Converged (2026-10 card-chrome audit) onto the canonical
       .bucket-card recipe (app.css) — was 4px radius + a raw border
       literal + a heavier shadow, drifting from the mp-bucket-wrap /
       bucket-card family this wrapper should read as. */
    border-radius: 6px;
    overflow: hidden;
    border: 1.5px solid var(--algo-card-border);
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.35),
                inset 0 1px 0 var(--white-06);
    /* Defensive background seal — prevents parent bleed if wrapper
       ever gains padding or a gap between child rows. Uses the
       elevated token so it matches algo-grid-chrome / ag-root-wrapper
       (the same surface family as the inner table rows). */
    background: var(--card-bg-elevated);
    /* Single-line header/grid boundary (2026-10, operator: "overlap
       the panel header bottom border ... so that it looks like a
       single border line") — SUPERSEDES the 2026-10 Part A "grid-
       adjacency gap" fix (which added `margin-top: var(--grid-header-
       gap)` specifically to separate CardHeader's bottom border from
       this wrapper's own top border, because they stacked flush into a
       thickened "double border" line). Rather than spacing the two
       borders apart, this drops the wrapper's own TOP border entirely
       (left/right/bottom unaffected) and removes the gap — CardHeader's
       `--ch-border-bottom` becomes the ONLY visible line at that seam,
       so there's nothing left to double up. A true pixel-overlap of two
       independent borders was considered and rejected: CardHeader's
       border (`--card-divider`, rgba(126,151,184,0.40)) and this
       wrapper's border (`--algo-card-border`, rgba(255,255,255,0.10))
       are different colors, so overlapping them would still show a
       color seam — dropping one outright is the only way to get a
       genuinely single, uniform line. */
    border-top: none;
    margin-top: 0;
  }

  .nav-bd-ag { width: 100%; }

  /* Operator 2026-07-01 rule (already applied to MarketPulse's bucket/
     summary/funds grids — see MarketPulse.svelte): the ag-Grid default
     draws a 1px --ag-border-color ring around .ag-root-wrapper (AG's own
     INNER DOM node, distinct from the outer `.ag-theme-algo` element's
     own separate `border` declared in app.css). This wrapper
     (.nav-bd-wrap) already supplies its own complete border via the
     .bucket-card recipe above, so .ag-root-wrapper's inner ring read as
     duplicate chrome stacking with zero gap against it. Zeroed here to
     match MarketPulse's existing treatment — removes ONE of the (up to)
     three border layers this stack could carry. The outer
     `.ag-theme-algo` element itself (`.nav-bd-ag`) still carries its own
     app.css-level `border: 1.5px solid rgba(255,255,255,0.1)` — verified
     via computed styles still present and flush against .nav-bd-wrap's
     own border on the left/right/bottom edges, same as MarketPulse's
     `.bucket-grid` (identical computed values there). That remaining
     side/bottom-edge double-border is a pre-existing, symmetric
     characteristic of both components — out of scope here; this pass
     only targeted the CardHeader-to-grid TOP-edge gap (see .nav-bd-wrap
     margin-top above), which is now a clean single separation. */
  :global(.nav-bd-ag .ag-root-wrapper) {
    border: none !important;
    border-radius: 0 !important;
  }

  /* Account-identity stripe + bg tint + weight now come from the shared
     app.css rule (.ag-theme-algo .ag-col-acct, driven by --acct-color) —
     this file's own competing override deleted (A2, 2026-09 audit). */

  .nav-bd-caption {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: var(--fs-sm);
    color: var(--algo-muted);
    letter-spacing: 0.04em;
    padding: 0.25rem 0.5rem;
    /* fix(ui): unify with BrokerHealthBadge's .algo-modal / the
       established var(--card-bg-gradient) convention — see the matching
       comment in PositionStrip.svelte's .ps-breakdown-panel. */
    background: var(--card-bg-gradient);
    border-top: 1px solid var(--slate-10);
  }
  .nav-bd-caption span {
    flex: 1;
  }

  .nav-bd-empty {
    padding: 1.2rem 0.8rem;
    text-align: center;
    color: rgba(155, 176, 208, 0.55);
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: var(--fs-lg);
    background: var(--card-bg-gradient);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: center;
    gap: 0.4rem;
  }

  /* Error state — red tint matching PerformancePage .perf-banner-error palette. */
  .nav-bd-error {
    background: rgba(248, 113, 113, 0.07);
    color: var(--c-short);
    border-top: 1px solid rgba(248, 113, 113, 0.25);
  }

  /* Slow/timed-out warning — amber tint matching the algo-theme warn palette. */
  .nav-bd-warn {
    background: rgba(251, 191, 36, 0.07);
    color: var(--c-action);
    border-top: 1px solid rgba(251, 191, 36, 0.25);
  }

  /* Hint (empty-but-loaded) — muted slate, same as the loading text. */
  .nav-bd-hint {
    color: rgba(155, 176, 208, 0.70);
  }

  .nav-bd-status-icon {
    font-size: var(--fs-xl);
    flex-shrink: 0;
  }

  .nav-bd-status-text {
    flex: 1 1 auto;
    min-width: 0;
  }

  .nav-bd-link {
    color: var(--c-info);
    text-decoration: underline;
    text-underline-offset: 2px;
  }
  .nav-bd-link:hover {
    color: #67e8f9;
  }

  /* Retry button — cyan-400 palette matching RefreshButton / PageHeaderActions
     so the operator doesn't have to relearn the "action" visual language. */
  .nav-bd-retry {
    flex-shrink: 0;
    padding: 0.15rem 0.6rem;
    border-radius: 3px;
    border: 1px solid rgba(34, 211, 238, 0.55);
    background: var(--c-info-14);
    color: var(--c-info);
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: var(--fs-md);
    font-weight: 700;
    letter-spacing: 0.05em;
    cursor: pointer;
    transition: background 120ms, border-color 120ms;
  }
  .nav-bd-retry:hover {
    background: var(--c-info-22);
    border-color: rgba(34, 211, 238, 0.80);
    color: #67e8f9;
  }


  /* Sprint 2 B1: numeric surface — digits align in columns (inherited by every value cell) */
  .nav-bd-wrap { font-variant-numeric: tabular-nums; }
</style>
