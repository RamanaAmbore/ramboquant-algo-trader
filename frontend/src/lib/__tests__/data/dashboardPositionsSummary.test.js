import { describe, it, expect } from 'vitest';
import { baseDayPnlForPosition, positionPrevMv, positionsLifetimePnlByAccount } from '$lib/data/nav.js';
import {
  summarizePositionsForDashboard,
  sumFilteredDayPnl,
  sumFilteredPrevMv,
  accumulateByAccount,
  overrideLifetimePnlFromMap,
  sumAllDayPnl,
} from '$lib/data/dashboardPositionsSummary.js';

// ── Oracles ──────────────────────────────────────────────────────────────
// Verbatim reproductions of dashboard/+page.svelte's PRE-consolidation
// per-row loop bodies (as committed before this refactor). The refactor's
// job was to compute `baseDayPnlForPosition(p)`/`positionPrevMv(p)` ONCE per
// row via `summarizePositionsForDashboard()` instead of re-deriving them
// independently inside `_todayPnl`, `_startingNav`, `_positionsSummary` and
// `_livePDay`, and to move the aggregation logic itself into this module's
// exported `sumFilteredDayPnl`/`sumFilteredPrevMv`/`accumulateByAccount`/
// `sumAllDayPnl` — the REAL functions the .svelte file now calls, imported
// directly here (not re-typed as a parallel "new" copy) so a typo in the
// shipped code would actually be caught by this test, the way Fix 2's test
// already exercises the real shipped `candidateMetricsSummary.js` exports.

function accountFilter(rows, accountsFilter) {
  if (!accountsFilter.length) return rows;
  const allow = new Set(accountsFilter);
  return rows.filter((r) => allow.has(String(r.account || '')));
}

/** Oracle: original `_todayPnl`'s positions-only leg. */
function oracleTodayPnlPositionsLeg(positions, eqAccounts) {
  let dayPnl = 0;
  let any = false;
  for (const p of accountFilter(positions, eqAccounts)) {
    const v = baseDayPnlForPosition(p);
    if (Number.isFinite(v)) { dayPnl += v; any = true; }
  }
  return { dayPnl, any };
}

/** Oracle: original `_startingNav`'s positions-only leg. */
function oracleStartingNavPositionsLeg(positions, eqAccounts) {
  let prevMv = 0;
  let any = false;
  for (const p of accountFilter(positions, eqAccounts)) {
    const v = positionPrevMv(p);
    if (v != null) { prevMv += v; any = true; }
  }
  return { prevMv, any };
}

/** Oracle: original `_positionsSummary`'s byAcct accumulation (day_pnl/pnl only). */
function oraclePositionsSummary(positions, eqAccounts) {
  const byAcct = {};
  for (const r of accountFilter(positions, eqAccounts)) {
    const a = String(r.account || '');
    if (!a) continue;
    if (!byAcct[a]) byAcct[a] = { account: a, day_pnl: 0, pnl: 0 };
    byAcct[a].day_pnl += baseDayPnlForPosition(r);
    byAcct[a].pnl     += Number(r.pnl) || 0;
  }
  return byAcct;
}

/** Oracle: original `_livePDay` (firm-wide, unfiltered). */
function oracleLivePDay(positions) {
  let s = 0;
  for (const p of positions) s += Number(baseDayPnlForPosition(p)) || 0;
  return s;
}

// ── Fixtures ─────────────────────────────────────────────────────────────

const FIXTURE_POSITIONS = [
  // Normal overnight-carried row with a usable prev_close.
  {
    account: 'ZG0790', tradingsymbol: 'RELIANCE', realised: 0, unrealised: 1200,
    pnl: 1200, prev_settlement_pnl: 500, prev_close: 2800, quantity: 10,
    average_price: 2750, overnight_quantity: 10,
  },
  // Second account, closed-and-reopened-style row (realised+unrealised both set).
  {
    account: 'ZJ6294', tradingsymbol: 'NIFTY26DECFUT', realised: -300, unrealised: 900,
    pnl: 600, prev_settlement_pnl: -100, prev_close: 24500, quantity: -50,
    average_price: 24600, overnight_quantity: -50,
  },
  // Same account as row 1 — exercises per-account summation across >1 row.
  {
    account: 'ZG0790', tradingsymbol: 'TCS', realised: 0, unrealised: -400,
    pnl: -400, prev_settlement_pnl: 0, prev_close: 3900, quantity: 5,
    average_price: 3950, overnight_quantity: 5,
  },
  // Brand-new intraday position (overnight_quantity=0, no prev_close) —
  // positionPrevMv falls back to avg_cost; baseDayPnlForPosition uses
  // prev_settlement_pnl=null -> base=0.
  {
    account: 'ZG0790', tradingsymbol: 'INFY', realised: 0, unrealised: 150,
    pnl: 150, prev_settlement_pnl: null, prev_close: 0, quantity: 20,
    average_price: 1500, overnight_quantity: 0,
  },
  // Overnight-carried row with NO usable prev_close at all — positionPrevMv
  // must return null (not a fabricated avg-cost value) and must be excluded
  // from the prevMv sum, exactly as the original oracle excludes it.
  {
    account: 'ZJ6294', tradingsymbol: 'BANKNIFTY26DECFUT', realised: 0, unrealised: -50,
    pnl: -50, prev_settlement_pnl: 10, prev_close: 0, quantity: 15,
    average_price: 48000, overnight_quantity: 15,
  },
  // Empty-account row — must be SKIPPED by _positionsSummary's byAcct
  // accumulation but INCLUDED by _todayPnl/_startingNav/_livePDay's
  // unconditional sums (no account check there).
  {
    account: '', tradingsymbol: 'ORPHAN', realised: 0, unrealised: 75,
    pnl: 75, prev_settlement_pnl: 0, prev_close: 100, quantity: 1,
    average_price: 90, overnight_quantity: 1,
  },
  // baseline_stale row — baseDayPnlForPosition substitutes the row's own
  // lifetime `pnl` instead of (total - base); must flow through identically
  // on both oracle and new paths since both call the SAME nav.js function.
  {
    account: 'D1####', tradingsymbol: 'GOLD26DECFUT', realised: 0, unrealised: 2000,
    pnl: 1800, prev_settlement_pnl: null, baseline_stale: true, prev_close: 85000,
    quantity: 1, average_price: 83000, overnight_quantity: 1,
  },
];

describe('summarizePositionsForDashboard', () => {
  it('computes dayPnl identical to baseDayPnlForPosition per row', () => {
    const out = summarizePositionsForDashboard(FIXTURE_POSITIONS);
    expect(out).toHaveLength(FIXTURE_POSITIONS.length);
    FIXTURE_POSITIONS.forEach((p, i) => {
      expect(out[i].dayPnl).toBe(baseDayPnlForPosition(p));
    });
  });

  it('computes prevMv identical to positionPrevMv per row, preserving null', () => {
    const out = summarizePositionsForDashboard(FIXTURE_POSITIONS);
    FIXTURE_POSITIONS.forEach((p, i) => {
      expect(out[i].prevMv).toBe(positionPrevMv(p));
    });
    // Row 4 (index 4) has overnight_quantity!=0 and prev_close<=0 -> null.
    expect(out[4].prevMv).toBeNull();
  });

  it('carries account (raw, not uppercased) and lifetime pnl through verbatim', () => {
    const out = summarizePositionsForDashboard(FIXTURE_POSITIONS);
    expect(out[0].account).toBe('ZG0790');
    expect(out[5].account).toBe(''); // empty-account row preserved as ''
    expect(out[0].pnl).toBe(1200);
  });

  it('handles null/undefined/non-array input as an empty result', () => {
    expect(summarizePositionsForDashboard(null)).toEqual([]);
    expect(summarizePositionsForDashboard(undefined)).toEqual([]);
    // @ts-expect-error — deliberately wrong runtime type, to confirm the
    // Array.isArray() guard, not something a real caller would ever pass.
    expect(summarizePositionsForDashboard('not-an-array')).toEqual([]);
    expect(summarizePositionsForDashboard([])).toEqual([]);
  });

  it('baseline_stale row substitutes lifetime pnl (1800), matching baseDayPnlForPosition directly', () => {
    const row = FIXTURE_POSITIONS[6];
    const out = summarizePositionsForDashboard([row]);
    expect(out[0].dayPnl).toBe(1800);
    expect(out[0].dayPnl).toBe(baseDayPnlForPosition(row));
  });
});

describe('dashboard consolidation parity — the REAL shipped sumFiltered*/accumulateByAccount/sumAllDayPnl match the old 4 independent loops', () => {
  const ACCOUNT_SCENARIOS = [
    { label: 'no account filter', eqAccounts: [] },
    { label: 'single-account filter', eqAccounts: ['ZG0790'] },
    { label: 'multi-account filter', eqAccounts: ['ZG0790', 'ZJ6294'] },
    { label: 'filter matching nothing', eqAccounts: ['NO_SUCH_ACCOUNT'] },
  ];

  for (const { label, eqAccounts } of ACCOUNT_SCENARIOS) {
    it(`_todayPnl positions leg (sumFilteredDayPnl) — ${label}`, () => {
      const summarized = summarizePositionsForDashboard(FIXTURE_POSITIONS);
      const oracle = oracleTodayPnlPositionsLeg(FIXTURE_POSITIONS, eqAccounts);
      const next = sumFilteredDayPnl(accountFilter(summarized, eqAccounts));
      expect(next.any).toBe(oracle.any);
      expect(next.dayPnl).toBeCloseTo(oracle.dayPnl, 9);
    });

    it(`_startingNav positions leg (sumFilteredPrevMv) — ${label}`, () => {
      const summarized = summarizePositionsForDashboard(FIXTURE_POSITIONS);
      const oracle = oracleStartingNavPositionsLeg(FIXTURE_POSITIONS, eqAccounts);
      const next = sumFilteredPrevMv(accountFilter(summarized, eqAccounts));
      expect(next.any).toBe(oracle.any);
      expect(next.prevMv).toBeCloseTo(oracle.prevMv, 9);
    });

    it(`_positionsSummary byAcct (accumulateByAccount) — ${label}`, () => {
      const summarized = summarizePositionsForDashboard(FIXTURE_POSITIONS);
      const oracle = oraclePositionsSummary(FIXTURE_POSITIONS, eqAccounts);
      const next = accumulateByAccount(accountFilter(summarized, eqAccounts), {});
      expect(Object.keys(next).sort()).toEqual(Object.keys(oracle).sort());
      for (const acct of Object.keys(oracle)) {
        expect(next[acct].day_pnl).toBeCloseTo(oracle[acct].day_pnl, 9);
        expect(next[acct].pnl).toBeCloseTo(oracle[acct].pnl, 9);
      }
      // Empty-account row must never appear as a bucket key on either side.
      expect(oracle['']).toBeUndefined();
      expect(next['']).toBeUndefined();
    });
  }

  it('_livePDay (sumAllDayPnl) — firm-wide, unfiltered, matches regardless of any account filter state', () => {
    const summarized = summarizePositionsForDashboard(FIXTURE_POSITIONS);
    const oracle = oracleLivePDay(FIXTURE_POSITIONS);
    const next = sumAllDayPnl(summarized);
    expect(next).toBeCloseTo(oracle, 9);
  });

  it('empty positions array — every leg returns its documented empty/zero state', () => {
    const summarized = summarizePositionsForDashboard([]);
    expect(summarized).toEqual([]);
    expect(sumFilteredDayPnl(accountFilter(summarized, [])).any).toBe(false);
    expect(sumFilteredPrevMv(accountFilter(summarized, [])).any).toBe(false);
    expect(accumulateByAccount(accountFilter(summarized, []), {})).toEqual({});
    expect(sumAllDayPnl(summarized)).toBe(0);
  });

  it('accumulateByAccount seeds pre-existing zeroed accounts in place (mirrors _seedSummaryByAcct usage)', () => {
    const seed = { ZG0790: { account: 'ZG0790', day_pnl: 0, pnl: 0, inv_val: 0, cur_val: 0 } };
    const summarized = summarizePositionsForDashboard(FIXTURE_POSITIONS);
    const result = accumulateByAccount(accountFilter(summarized, []), seed);
    expect(result).toBe(seed); // mutated in place, not a new object
    expect(result.ZG0790.day_pnl).toBeCloseTo(
      oraclePositionsSummary(FIXTURE_POSITIONS, []).ZG0790.day_pnl, 9,
    );
  });
});

// ── 2026-12-14 fix: _positionsSummary's row.pnl override ──────────────────
// Calls the REAL shipped `overrideLifetimePnlFromMap()` export (imported
// directly above, not re-typed as a parallel copy — the .svelte file calls
// this exact function inside its `$selectedStrategyId == null` guard) on
// top of the real shipped `accumulateByAccount()`, to confirm the final
// displayed per-account `pnl` matches `portfolioAggregates.
// livePositionsPnlByAccount` exactly. `portfolioStore.svelte.js`'s own
// `_livePositionsPnlByAccount` derived calls this SAME real
// `positionsLifetimePnlByAccount()` (nav.js) function, so building the
// "map" from it here (rather than hand-typing a fixture map) means a
// formula drift in that shared function would also be caught here, not
// just a wiring typo in the .svelte call site.
describe('_positionsSummary row.pnl override — matches portfolioAggregates.livePositionsPnlByAccount exactly', () => {
  const MULTI_ACCOUNT_FIXTURE = [
    { account: 'ZG0790', tradingsymbol: 'RELIANCE', pnl: 1200, prev_settlement_pnl: 500, prev_close: 2800, quantity: 10, average_price: 2750, overnight_quantity: 10, realised: 0, unrealised: 1200 },
    { account: 'ZG0790', tradingsymbol: 'TCS',      pnl: -400, prev_settlement_pnl: 0,   prev_close: 3900, quantity: 5,  average_price: 3950, overnight_quantity: 5,  realised: 0, unrealised: -400 },
    { account: 'ZJ6294', tradingsymbol: 'NIFTY26DECFUT', pnl: 600, prev_settlement_pnl: -100, prev_close: 24500, quantity: -50, average_price: 24600, overnight_quantity: -50, realised: -300, unrealised: 900 },
    { account: 'd1####', tradingsymbol: 'GOLD26DECFUT', pnl: 300, prev_settlement_pnl: 0, prev_close: 85000, quantity: 1, average_price: 83000, overnight_quantity: 1, realised: 0, unrealised: 300 },
  ];

  it('overrides every seeded account row.pnl to the map value when the map AGREES with the raw accumulation (identity-case, no strategy filter)', () => {
    const summarized = summarizePositionsForDashboard(MULTI_ACCOUNT_FIXTURE);
    const byAcct = accumulateByAccount(accountFilter(summarized, []), {});
    const liveMap = positionsLifetimePnlByAccount(MULTI_ACCOUNT_FIXTURE);
    overrideLifetimePnlFromMap(byAcct, liveMap);

    for (const acct of Object.keys(byAcct)) {
      expect(byAcct[acct].pnl).toBe(liveMap[acct.toUpperCase()]);
    }
    expect(byAcct.ZG0790.pnl).toBe(800);   // 1200 + (-400)
    expect(byAcct.ZJ6294.pnl).toBe(600);
    expect(byAcct['d1####'].pnl).toBe(300);
  });

  it('overrides to a DIVERGENT map value, not the raw accumulated total — proves the helper actually reads the map rather than being a no-op', () => {
    // A hand-built map that deliberately disagrees with the raw Σ r.pnl
    // accumulated below (800/600/300) — this is the real-world shape
    // during a degraded-fetch window, where `livePositionsPnlByAccount`
    // freezes at its last-good value while the per-row accumulation keeps
    // recomputing fresh (see this module's header "Exception" note).
    const summarized = summarizePositionsForDashboard(MULTI_ACCOUNT_FIXTURE);
    const byAcct = accumulateByAccount(accountFilter(summarized, []), {});
    expect(byAcct.ZG0790.pnl).toBe(800);
    expect(byAcct['d1####'].pnl).toBe(300);

    const divergentMap = { ZG0790: 9999, 'D1####': -7 }; // no ZJ6294 key
    overrideLifetimePnlFromMap(byAcct, divergentMap);

    expect(byAcct.ZG0790.pnl).toBe(9999);
    // Account key 'd1####' is lowercase on the row; the map key is
    // uppercase — proves the lookup actually uppercases, not a raw
    // string-equality miss that would silently fall through to the old
    // value.
    expect(byAcct['d1####'].pnl).toBe(-7);
    // ZJ6294 has no entry in divergentMap — keeps its raw accumulated 600.
    expect(byAcct.ZJ6294.pnl).toBe(600);
  });

  it('a seeded zero-position account (not present in liveMap) keeps its seeded 0, never crashes on a missing key', () => {
    const byAcct = { 'D2####': { account: 'D2####', day_pnl: 0, pnl: 0, inv_val: 0, cur_val: 0 } };
    const liveMap = positionsLifetimePnlByAccount(MULTI_ACCOUNT_FIXTURE); // has no D2#### key
    overrideLifetimePnlFromMap(byAcct, liveMap);
    expect(byAcct['D2####'].pnl).toBe(0);
  });

  it('a null/undefined map is a complete no-op — every row keeps its raw accumulated pnl', () => {
    const summarized = summarizePositionsForDashboard(MULTI_ACCOUNT_FIXTURE);
    const byAcct = accumulateByAccount(accountFilter(summarized, []), {});
    const before = JSON.parse(JSON.stringify(byAcct));
    overrideLifetimePnlFromMap(byAcct, null);
    expect(byAcct).toEqual(before);
    overrideLifetimePnlFromMap(byAcct, undefined);
    expect(byAcct).toEqual(before);
  });

  it('matches NavBreakdown/MarketPulse\'s own per-account figure for the same account (cross-surface parity)', () => {
    // The same map (`livePositionsPnlByAccount`) feeds NavBreakdown's
    // `_pByAcct.lifetimePnl` and MarketPulse's `positionsSummaryData.pnl`
    // (both source-grep-pinned in wave2ConsolidationSourceGrep.test.js) —
    // this confirms the dashboard card's own figure is numerically the
    // IDENTICAL value those two surfaces would show for 'ZJ6294'.
    const summarized = summarizePositionsForDashboard(MULTI_ACCOUNT_FIXTURE);
    const byAcct = accumulateByAccount(accountFilter(summarized, []), {});
    const liveMap = positionsLifetimePnlByAccount(MULTI_ACCOUNT_FIXTURE);
    overrideLifetimePnlFromMap(byAcct, liveMap);

    const navBreakdownFigure = liveMap['ZJ6294'.toUpperCase()] ?? 0; // _pByAcct's own read
    expect(byAcct.ZJ6294.pnl).toBe(navBreakdownFigure);
  });
});
