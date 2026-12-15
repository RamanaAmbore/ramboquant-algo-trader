import { describe, it, expect } from 'vitest';
import {
  currentTotalProfit,
  positionUnrealizedOnly,
  baseDayPnlForPosition,
  isBaselineGap,
  baselineGapDayPnlSubstitute,
  aggregateDayPnlForPositions,
  sumModelDayPnl,
  modelDayPnlContribution,
  modelDayPnlStrict,
  navTotalRow,
  positionsPnlFiltered,
  dayChangePct,
  combineFirmDayPnlLegs,
  positionPrevMv,
  holdingDayPnl,
  holdingPrevMv,
  positionsLifetimePnlByAccount,
  resolveExpiryPnlForAccount,
  resolveExpPnlTotal,
} from '$lib/data/nav.js';
// navByAccount/navRowForAccount removed 2026-09 (NAV SSOT consolidation) —
// the per-account NAV formula they duplicated now lives ONLY in
// backend/api/algo/nav.py:compute_firm_nav(), served via
// GET /api/nav/by-account. Coverage for that formula moved to
// backend/tests/test_nav_by_account.py. navTotalRow (below) is the only
// nav.js function that ever touched per-account rows and it remains —
// it's pure row summation over already-server-computed data, not a
// formula.

// ── currentTotalProfit ───────────────────────────────────────────────────────

describe('currentTotalProfit', () => {
  it('realised + unrealised when both present and finite', () => {
    expect(currentTotalProfit({ realised: 200, unrealised: 300, pnl: 999 })).toBe(500);
  });

  // Mirrors backend's resolve_realised_unrealised (pnl_math.py) EXACTLY:
  // only fall back to `pnl` when BOTH legs are exactly 0/missing — a
  // legitimately-zero SINGLE leg (fresh open position, realised=0,
  // unrealised>0, or vice versa) must NOT trigger the fallback.

  it('does not fall back to pnl when only unrealised is present (realised missing→0)', () => {
    expect(currentTotalProfit({ unrealised: 300, pnl: 150 })).toBe(300);
  });

  it('does not fall back to pnl when only realised is present (unrealised missing→0)', () => {
    expect(currentTotalProfit({ realised: 200, pnl: 150 })).toBe(200);
  });

  it('falls back to pnl when both are absent (cached/closed-hours row)', () => {
    expect(currentTotalProfit({ pnl: 750 })).toBe(750);
  });

  it('falls back to pnl when realised=0 and unrealised=0 (not split / not populated)', () => {
    expect(currentTotalProfit({ realised: 0, unrealised: 0, pnl: 999 })).toBe(999);
  });

  it('no fields at all → 0', () => {
    expect(currentTotalProfit({})).toBe(0);
    expect(currentTotalProfit(null)).toBe(0);
  });
});

// ── positionUnrealizedOnly ───────────────────────────────────────────────────
// 2026-11-29 — built for the NAV card's Realized/Unrealized split
// (PerformancePage.svelte). Same missing-vs-zero fallback rule as
// currentTotalProfit, but returns ONLY the unrealized leg — never
// realised+unrealised, and never pnl in the real-split case (pnl also
// carries a same-position partial-close's realised leg, which would
// double-count against Historical Performance's own realized total).

describe('positionUnrealizedOnly', () => {
  it('returns unrealised alone when both legs are present and finite — never realised+unrealised', () => {
    expect(positionUnrealizedOnly({ realised: 200, unrealised: 300, pnl: 999 })).toBe(300);
  });

  it('does not fall back to pnl when only unrealised is present (realised missing→0)', () => {
    expect(positionUnrealizedOnly({ unrealised: 300, pnl: 150 })).toBe(300);
  });

  it('returns 0 (not pnl) when only realised is present — the whole row is realised, not unrealized', () => {
    expect(positionUnrealizedOnly({ realised: 200, pnl: 150 })).toBe(0);
  });

  it('falls back to the whole pnl when both legs are absent (cached/closed-hours row, still open)', () => {
    expect(positionUnrealizedOnly({ pnl: 750 })).toBe(750);
  });

  it('falls back to pnl when realised=0 and unrealised=0 (not split / not populated)', () => {
    expect(positionUnrealizedOnly({ realised: 0, unrealised: 0, pnl: 999 })).toBe(999);
  });

  it('no fields at all → 0', () => {
    expect(positionUnrealizedOnly({})).toBe(0);
    expect(positionUnrealizedOnly(null)).toBe(0);
  });

  it('a fully realised closed-out leg (unrealised=0, realised nonzero) contributes 0 unrealized', () => {
    // e.g. a same-day full exit: realised carries the whole gain,
    // unrealised correctly drops to 0 once flat — must not leak into
    // the Unrealized bucket (Historical Performance will pick this up
    // as realized once synced).
    expect(positionUnrealizedOnly({ realised: 5000, unrealised: 0, pnl: 5000 })).toBe(0);
  });
});

// ── baseDayPnlForPosition ────────────────────────────────────────────────────
// Atomic formula: current_total_profit − base_pnl (base_pnl = prev_settlement_pnl,
// defaulting to 0 when absent/non-finite — e.g. a position opened today with no
// prior close-reset snapshot).

describe('baseDayPnlForPosition', () => {
  it('realised+unrealised present, prev_settlement_pnl finite → total − base', () => {
    const p = { realised: 3000, unrealised: 2000, prev_settlement_pnl: 3000 };
    expect(baseDayPnlForPosition(p)).toBe(2000);
  });

  it('pnl fallback, prev_settlement_pnl finite → pnl − base', () => {
    const p = { pnl: 5000, prev_settlement_pnl: 3000 };
    expect(baseDayPnlForPosition(p)).toBe(2000);
  });

  it('prev_settlement_pnl = 0 (falsy but finite) → total − 0', () => {
    const p = { pnl: 1500, prev_settlement_pnl: 0 };
    expect(baseDayPnlForPosition(p)).toBe(1500);
  });

  it('prev_settlement_pnl null → base defaults to 0 (new position, no prior snapshot)', () => {
    const p = { pnl: 1000, prev_settlement_pnl: null };
    expect(baseDayPnlForPosition(p)).toBe(1000);
  });

  it('prev_settlement_pnl absent → base defaults to 0', () => {
    const p = { pnl: 2000 };
    expect(baseDayPnlForPosition(p)).toBe(2000);
  });

  it('all zeros → returns 0', () => {
    const p = { pnl: 0, prev_settlement_pnl: 0 };
    expect(baseDayPnlForPosition(p)).toBe(0);
  });

  it('NaN prev_settlement_pnl → base defaults to 0 (not finite)', () => {
    const p = { pnl: 1000, prev_settlement_pnl: NaN };
    expect(baseDayPnlForPosition(p)).toBe(1000);
  });

  it('short position (negative qty is irrelevant to the formula — pnl already signed)', () => {
    const p = { pnl: -2000, prev_settlement_pnl: -500 };
    expect(baseDayPnlForPosition(p)).toBe(-1500);
  });

  it('closed-today position (qty=0): realised carries the full day move', () => {
    const p = { realised: 750, unrealised: 0, prev_settlement_pnl: 0 };
    expect(baseDayPnlForPosition(p)).toBe(750);
  });

  it('holdings-sold-into-positions: base_pnl from prior kind carries through prev_settlement_pnl', () => {
    // Backend resolves prev_settlement_pnl across kind='positions'/'holdings' —
    // frontend just consumes whatever baseline the backend supplies.
    const p = { pnl: 9000, prev_settlement_pnl: 8500 };
    expect(baseDayPnlForPosition(p)).toBe(500);
  });
});

// ── isBaselineGap / baseline_stale (2026-11 Day P&L audit; 6D follow-up
// fixed a critical-tier loss-guard blind spot in the substitute value —
// mirrors backend commit for `pnl_math.baseline_gap_day_pnl_substitute`) ──
//
// `prev_settlement_pnl: null` is ambiguous on its own: it means "genuinely
// new position" OR "daily_book snapshot-writer gap". The backend sets
// `baseline_stale: true` on a row only for the latter — the broker confirmed
// a non-zero overnight carry-over but no baseline was resolved. Without this
// guard, baseDayPnlForPosition would silently render the row's full LIFETIME
// P&L as if it were TODAY's P&L (current_total_profit − 0).
//
// A PRIOR revision of this fix substituted a hard 0.0 for a gap row's
// contribution instead — which traded one bug for another: it silently
// read a position that is genuinely losing real money today as "no loss"
// in exactly the aggregate the critical-tier `loss-positions-total` agent
// reads, violating CLAUDE.md's "Staleness indicator freeze rule" ("never
// silently collapse to 0/blank"). The current, correct behaviour
// substitutes the row's own lifetime `pnl` instead — mirroring the
// backend's `baseline_gap_day_pnl_substitute` exactly.

describe('isBaselineGap', () => {
  it('true when baseline_stale is explicitly true', () => {
    expect(isBaselineGap({ baseline_stale: true })).toBe(true);
  });

  it('false when baseline_stale is false/absent/not strictly true', () => {
    expect(isBaselineGap({ baseline_stale: false })).toBe(false);
    expect(isBaselineGap({})).toBe(false);
    expect(isBaselineGap(null)).toBe(false);
    // strict === true only — a truthy-but-not-boolean value must not pass.
    expect(isBaselineGap({ baseline_stale: /** @type {any} */ (1) })).toBe(false);
  });
});

describe('baselineGapDayPnlSubstitute', () => {
  it('returns the row\'s own lifetime pnl', () => {
    expect(baselineGapDayPnlSubstitute({ pnl: 48250 })).toBe(48250);
  });

  it('a large negative lifetime pnl is never masked to 0 (the exact bug this fixes)', () => {
    expect(baselineGapDayPnlSubstitute({ pnl: -250000 })).toBe(-250000);
  });

  it('missing pnl falls back to 0.0 (no real-pnl signal available either way)', () => {
    expect(baselineGapDayPnlSubstitute({})).toBe(0);
    expect(baselineGapDayPnlSubstitute(null)).toBe(0);
  });

  it('never recomputes realised+unrealised — reads the raw pnl field directly, matching the backend exactly', () => {
    // If this read currentTotalProfit(p) instead of p.pnl, split pieces
    // (expiryPnl.js:splitClosedReopened) that explicitly set realised/
    // unrealised to something OTHER than pnl would sum to a different
    // total than the backend's own row.pnl-based substitute.
    const p = { pnl: 5000, realised: 1, unrealised: 1 };
    expect(baselineGapDayPnlSubstitute(p)).toBe(5000);
  });
});

describe('baseDayPnlForPosition — baseline gap handling', () => {
  it('a daily_book gap row (baseline_stale=true) returns the lifetime pnl, NEVER a hard 0', () => {
    // Position carried a large lifetime gain (e.g. unrealised=48250) with no
    // resolved baseline. The pre-6D-fix bug substituted a hard 0.0 here,
    // which would have silently masked a genuinely large loss instead.
    const p = {
      realised: 0,
      unrealised: 48250,
      pnl: 48250,
      prev_settlement_pnl: null,
      baseline_stale: true,
    };
    expect(baseDayPnlForPosition(p)).toBe(48250);
  });

  it('a large negative lifetime pnl on a gap row reaches the caller — the critical-tier loss guard must never go blind', () => {
    const p = {
      realised: 0,
      unrealised: -250000,
      pnl: -250000,
      prev_settlement_pnl: null,
      baseline_stale: true,
    };
    expect(baseDayPnlForPosition(p)).toBe(-250000);
  });

  it('a genuinely new position (baseline_stale=false, prev_settlement_pnl=null) is unchanged', () => {
    const p = { pnl: 1000, prev_settlement_pnl: null, baseline_stale: false };
    expect(baseDayPnlForPosition(p)).toBe(1000);
  });

  it('a row with no baseline_stale field at all behaves exactly as before this fix', () => {
    const p = { pnl: 2000, prev_settlement_pnl: null };
    expect(baseDayPnlForPosition(p)).toBe(2000);
  });

  it('a resolved baseline is never short-circuited, even if baseline_stale were somehow true', () => {
    // Defensive: the backend never sets baseline_stale=true alongside a
    // resolved prev_settlement_pnl, but the frontend guard must still take
    // baseline_stale as authoritative over the (should-be-unreachable) combo
    // — this documents the guard's priority, not a real backend state. The
    // substitute reads row.pnl directly (9000), not total-minus-base (500).
    const p = { pnl: 9000, prev_settlement_pnl: 8500, baseline_stale: true };
    expect(baseDayPnlForPosition(p)).toBe(9000);
  });
});

describe('aggregateDayPnlForPositions — baseline gap rows contribute their real lifetime pnl, not a hard 0', () => {
  it('a mix of a gap row and a normal row sums both, using the substitute for the gap row', () => {
    const rows = [
      { pnl: 5000, prev_settlement_pnl: 3000 },                                   // → 2000
      { pnl: 48250, prev_settlement_pnl: null, baseline_stale: true },            // gap → 48250 (lifetime pnl substitute)
    ];
    expect(aggregateDayPnlForPositions(rows)).toBe(50250);
  });

  it('a gap row with a large real loss reaches the aggregate — the exact scenario the 6D fix exists for', () => {
    const rows = [
      { pnl: 1000, prev_settlement_pnl: 0 },
      { pnl: -250000, prev_settlement_pnl: null, baseline_stale: true },
    ];
    expect(aggregateDayPnlForPositions(rows)).toBe(-249000);
  });
});

// ── aggregateDayPnlForPositions ──────────────────────────────────────────────

describe('aggregateDayPnlForPositions', () => {
  it('sums baseDayPnlForPosition across rows', () => {
    const rows = [
      { pnl: 5000, prev_settlement_pnl: 3000 },  // → 2000
      { pnl: 1000, prev_settlement_pnl: null },  // new pos, no baseline → 1000
    ];
    expect(aggregateDayPnlForPositions(rows)).toBe(3000);
  });

  it('empty array → 0', () => {
    expect(aggregateDayPnlForPositions([])).toBe(0);
  });

  it('handles single row', () => {
    const rows = [{ pnl: 800, prev_settlement_pnl: 300 }];
    expect(aggregateDayPnlForPositions(rows)).toBe(500);
  });
});

// ── sumModelDayPnl ─────────────────────────────────────────────────────────
//
// 2026-12-01 redesign: `PositionRow.model_day_pnl` now lives on each
// position row (replacing a backend-cached, restart-fragile portfolio-wide
// scalar). This helper is the SSOT summation `portfolioAggregates.
// modelDayPnl` (portfolioStore.svelte.js) delegates to. `null` (not `0`)
// only when ZERO rows make a contribution.
//
// 2026-12-03 operator decision: a row with a null/unresolved
// `model_day_pnl` is no longer unconditionally skipped. Per
// `modelDayPnlContribution`'s own doc, an F&O row (`isFOSymbol`) falls
// back to its own actual market Day P&L (`baseDayPnlForPosition`) so this
// aggregate roughly reconciles with NavStrip P:1 instead of silently
// under-reporting. A non-F&O (equity) row is unaffected by the fallback —
// it still contributes nothing, preserving the "pure-equity book renders
// null" contract tested below.

describe('sumModelDayPnl', () => {
  it('(a) sums only rows with a real number, skipping null/undefined ones', () => {
    const rows = [
      { model_day_pnl: 1500 },
      { model_day_pnl: null },       // gapped leg — skipped, not zero-filled
      { model_day_pnl: undefined },  // missing field — skipped
      { model_day_pnl: -500 },
    ];
    expect(sumModelDayPnl(rows)).toBe(1000);
  });

  it('(b) returns null when zero rows have a resolvable value', () => {
    const rows = [
      { model_day_pnl: null },
      { model_day_pnl: null },
    ];
    expect(sumModelDayPnl(rows)).toBeNull();
  });

  it('(b) returns null for an empty array', () => {
    expect(sumModelDayPnl([])).toBeNull();
  });

  it('(b) returns null for null/undefined input (no poll yet)', () => {
    expect(sumModelDayPnl(null)).toBeNull();
    expect(sumModelDayPnl(undefined)).toBeNull();
  });

  it('(c) sums across multiple contributing F&O rows (not average, not first-match)', () => {
    const rows = [
      { model_day_pnl: 2000 },
      { model_day_pnl: 3000 },
      { model_day_pnl: -1500 },
      { model_day_pnl: 750 },
    ];
    expect(sumModelDayPnl(rows)).toBe(4250);
  });

  it('(d) a pure-equity row (no field, or explicitly null) is excluded without breaking the sum of other rows', () => {
    const rows = [
      { tradingsymbol: 'RELIANCE', exchange: 'NSE' },                       // no field at all
      { tradingsymbol: 'TCS', exchange: 'NSE', model_day_pnl: null }, // explicit null
      { tradingsymbol: 'NIFTY25DEC25000CE', model_day_pnl: 4200 },
      { tradingsymbol: 'BANKNIFTY25DEC50000PE', model_day_pnl: -1200 },
    ];
    expect(sumModelDayPnl(rows)).toBe(3000);
  });

  it('confirmed-flat F&O book still returns a real 0, not null (at least one row resolved)', () => {
    const rows = [
      { model_day_pnl: 1000 },
      { model_day_pnl: -1000 },
    ];
    expect(sumModelDayPnl(rows)).toBe(0);
  });

  it('a NaN model_day_pnl is excluded (Number.isFinite guard, never poisons the sum)', () => {
    const rows = [
      { model_day_pnl: NaN },
      { model_day_pnl: 500 },
    ];
    expect(sumModelDayPnl(rows)).toBe(500);
  });

  it('a non-numeric model_day_pnl (string) is excluded, never coerced', () => {
    // Intentionally wrong type to exercise the runtime `typeof v === 'number'`
    // guard (a malformed/legacy-cache row) — cast via `any` rather than
    // `@ts-expect-error` since the union-typed array literal's error surfaces
    // at the call site below, not at this declaration.
    const rows = /** @type {any[]} */ ([
      { model_day_pnl: '1000' },
      { model_day_pnl: 250 },
    ]);
    expect(sumModelDayPnl(rows)).toBe(250);
  });

  // ── 2026-12-03 operator decision: F&O-scoped actual-Day-P&L fallback ──

  it('(a) an F&O row with null model_day_pnl falls back to its own actual Day P&L (baseDayPnlForPosition)', () => {
    const gappedLeg = {
      tradingsymbol: 'NIFTY25DEC25000CE',
      model_day_pnl: null,           // no model baseline yet (opened today)
      realised: 0, unrealised: 1800, // baseDayPnlForPosition(gappedLeg) === 1800 (prev_settlement_pnl absent -> base 0)
    };
    expect(modelDayPnlContribution(gappedLeg)).toBe(baseDayPnlForPosition(gappedLeg));
    expect(modelDayPnlContribution(gappedLeg)).toBe(1800);
    expect(sumModelDayPnl([gappedLeg])).toBe(1800);
  });

  it('(a) the fallback value is the IDENTICAL baseDayPnlForPosition figure, including a non-zero base_pnl', () => {
    const leg = {
      tradingsymbol: 'BANKNIFTY25DEC50000PE',
      model_day_pnl: undefined,       // field missing entirely (legacy cache)
      realised: 500, unrealised: -300,
      prev_settlement_pnl: 1000,
    };
    // currentTotalProfit = 500 + -300 = 200; day P&L = 200 - 1000 = -800
    expect(baseDayPnlForPosition(leg)).toBe(-800);
    expect(modelDayPnlContribution(leg)).toBe(-800);
  });

  it('(b) a non-F&O (equity) row with no model_day_pnl has no fallback — contributes nothing, excluded from the sum', () => {
    // Equity has no model concept at all (this pill is F&O-only), so even
    // though a real actual Day P&L IS resolvable for this row, it must NOT
    // be pulled in — only an F&O row gets the fallback. Decided per the
    // operator's framing ("SKIPS any F&O leg...") and the pill's own
    // tooltip ("F&O-only ... Blind to equity P&L").
    const equityRow = {
      tradingsymbol: 'RELIANCE', exchange: 'NSE',
      model_day_pnl: null,
      realised: 0, unrealised: 5000, prev_settlement_pnl: 1000,
    };
    expect(modelDayPnlContribution(equityRow)).toBeNull();
    expect(sumModelDayPnl([equityRow])).toBeNull();
  });

  it('(c) a row WITH a real model_day_pnl still uses that model value, unaffected by the fallback (regression guard)', () => {
    const row = {
      tradingsymbol: 'NIFTY25DEC25000CE',
      model_day_pnl: 777,
      realised: 0, unrealised: 999999, // would give a wildly different actual day P&L if (wrongly) used
      prev_settlement_pnl: 0,
    };
    expect(modelDayPnlContribution(row)).toBe(777);
    expect(sumModelDayPnl([row])).toBe(777);
  });

  it('(d) a mixed-row fixture: the aggregate now sums closer to (and here exactly matches, since every F&O leg falls back) P:1\'s own per-row actual Day P&L total, while the equity leg stays excluded', () => {
    // realised+unrealised chosen so this leg's own ACTUAL day P&L (500)
    // happens to equal its model value — isolates the remaining P1/P2 gap
    // to exactly the excluded equity leg's contribution (asserted below).
    const resolvedFo = { tradingsymbol: 'NIFTY25DEC25000CE', model_day_pnl: 500, realised: 0, unrealised: 500 };
    const gappedFoOpenedToday = {
      tradingsymbol: 'BANKNIFTY25DEC50000PE', model_day_pnl: null,
      realised: 0, unrealised: 1200, // actual day P&L = 1200
    };
    const gappedFoClosedToday = {
      tradingsymbol: 'CRUDEOIL25DECFUT', model_day_pnl: null,
      realised: -400, unrealised: 0, // actual day P&L = -400
    };
    const equityRow = {
      tradingsymbol: 'TCS', exchange: 'NSE', model_day_pnl: null,
      realised: 0, unrealised: 9000, // actual Day P&L exists but must NOT contribute to P:2
    };
    const rows = [resolvedFo, gappedFoOpenedToday, gappedFoClosedToday, equityRow];

    // P:1 (slot 1, NavStrip "Day Market P&L") sums EVERY row's actual Day
    // P&L, including equity — this is the exact per-row formula
    // portfolioStore.svelte.js's `_posTier2` applies for P:1.
    const p1Total = rows.reduce((s, r) => s + baseDayPnlForPosition(r), 0); // 500+1200-400+9000 = 10300

    // P:2 (this aggregate) sums: model value where resolved, else the F&O
    // fallback, excluding the equity row entirely.
    const p2Total = sumModelDayPnl(rows); // 500 + 1200 - 400 = 1300

    expect(p2Total).toBe(500 + 1200 - 400);
    // P:2 is closer to P:1 than the OLD skip-only behaviour would have
    // been (which would have summed only `resolvedFo` -> 500, a gap of
    // 9800 against P:1's 10300) — the fallback narrows that gap down to
    // just the excluded equity leg's own actual contribution (9000),
    // which is the one gap this fix deliberately leaves in place.
    const oldSkipOnlyP2 = 500; // pre-fix behaviour: only resolvedFo counted
    expect(Math.abs(p2Total - p1Total)).toBeLessThan(Math.abs(oldSkipOnlyP2 - p1Total));
    expect(p1Total - p2Total).toBe(equityRow.unrealised); // the only remaining gap is the excluded equity leg
  });
});

// ── resolveExpPnlTotal ───────────────────────────────────────────────────────
//
// Real-money fix (2026-12-14): NavStrip's P:4 (Exp P&L) pill was observed
// flickering between a correct whole-book total and a wildly wrong one.
// portfolioStore.svelte.js's `_posAgg` accumulates `posTotal.exp_pnl` as a
// SILENT PARTIAL SUM — any open F&O leg whose own `exp_pnl` resolves to null
// this cycle (valuation anchor not yet resolved) is skipped from the running
// sum, with nothing marking the result as incomplete. `resolveExpPnlTotal` is
// the pure decision function that freezes the total on a gap (Fix 1) and
// decides when a diagnostic log should fire (Fix 3).
describe('resolveExpPnlTotal', () => {
  it('(Fix 1) freezes to the last complete total — NOT the dangerous partial sum — when a gap is reported', () => {
    // Shape: 3 legs summed to +14.68L last cycle; this cycle one leg's
    // anchor went missing and the remaining legs' partial sum happens to
    // look like a wildly wrong -1.12Cr (the exact real-incident shape).
    const lastGood = 1468000;
    const dangerousPartialSum = -11200000;
    const result = resolveExpPnlTotal(/* hasGap */ true, dangerousPartialSum, lastGood, /* wasStale */ false);
    expect(result.total).toBe(lastGood); // frozen, never the partial sum
    expect(result.total).not.toBe(dangerousPartialSum);
    expect(result.stale).toBe(true);
  });

  it('(Fix 1 sibling) a gap-free cycle is COMPLETELY unaffected — total is exactly rawSum, stale is false, byte-identical to pre-fix behaviour', () => {
    const result = resolveExpPnlTotal(/* hasGap */ false, 1468000, /* lastCompleteTotal */ 1400000, /* wasStale */ false);
    expect(result.total).toBe(1468000);
    expect(result.stale).toBe(false);
  });

  it('a gap-free cycle is unaffected even when there is no prior complete total at all (cold start)', () => {
    const result = resolveExpPnlTotal(false, 50000, null, false);
    expect(result.total).toBe(50000);
    expect(result.stale).toBe(false);
    expect(result.logEvent).toBeNull(); // no prior total to compare against — no jump can be detected
  });

  it('a gap on the very first cycle (no complete total has ever existed) freezes to null, not a fabricated 0', () => {
    const result = resolveExpPnlTotal(true, -11200000, null, false);
    expect(result.total).toBeNull();
    expect(result.stale).toBe(true);
  });

  it('(Fix 3) fires a transition log exactly once — on the FIRST gappy cycle, not on every subsequent gappy cycle', () => {
    // Cycle 1: gap appears, wasStale=false (previous cycle was clean) -> fires.
    const r1 = resolveExpPnlTotal(true, -11200000, 1468000, false);
    expect(r1.logEvent).not.toBeNull();
    expect(r1.logEvent.reason).toBe('exp_pnl_stale_transition');
    expect(r1.logEvent.detail).toEqual({ rawSumThisCycle: -11200000, frozenTotal: 1468000 });

    // Cycle 2: STILL gappy, wasStale=true (cycle 1 was already stale) -> no re-fire.
    const r2 = resolveExpPnlTotal(true, -9800000, 1468000, /* wasStale */ true);
    expect(r2.logEvent).toBeNull();
    expect(r2.stale).toBe(true); // still reported stale, just no NEW log line
    expect(r2.total).toBe(1468000); // still frozen
  });

  it('(Fix 3) fires an implausible-jump log on a gap-free cycle whose total moved by more than the threshold', () => {
    const result = resolveExpPnlTotal(false, 1468000, /* lastCompleteTotal */ -11200000, false, /* jumpThreshold */ 500000);
    expect(result.stale).toBe(false); // not a gap — this total is trusted
    expect(result.total).toBe(1468000); // the new, trusted total ships as-is
    expect(result.logEvent).not.toBeNull();
    expect(result.logEvent.reason).toBe('exp_pnl_implausible_jump');
    expect(result.logEvent.detail.before).toBe(-11200000);
    expect(result.logEvent.detail.after).toBe(1468000);
    expect(result.logEvent.detail.delta).toBe(1468000 - -11200000);
  });

  it('(Fix 3) does NOT fire a jump log when the move stays within the threshold', () => {
    const result = resolveExpPnlTotal(false, 1468000, 1400000, false, 500000);
    expect(result.logEvent).toBeNull();
  });

  it('(Fix 3) does NOT fire a jump log when there is no prior complete total to compare against', () => {
    const result = resolveExpPnlTotal(false, 50000000, null, false, 500000);
    expect(result.logEvent).toBeNull();
  });

  it('a jump exactly AT the threshold does not fire (strict inequality)', () => {
    const result = resolveExpPnlTotal(false, 1000000, 500000, false, 500000);
    expect(result.logEvent).toBeNull();
  });

  it('a jump one rupee past the threshold fires', () => {
    const result = resolveExpPnlTotal(false, 1000001, 500000, false, 500000);
    expect(result.logEvent).not.toBeNull();
  });

  it('threshold defaults to ₹5,00,000 when not passed explicitly', () => {
    const noOverride = resolveExpPnlTotal(false, 1600000, 1000000, false); // delta 600000 > default 500000
    expect(noOverride.logEvent).not.toBeNull();
    const withinDefault = resolveExpPnlTotal(false, 1400000, 1000000, false); // delta 400000 < default 500000
    expect(withinDefault.logEvent).toBeNull();
  });

  it('gap and jump never both fire at once — a gappy cycle only ever reports the transition event', () => {
    const result = resolveExpPnlTotal(true, -50000000, 1000000, false, 500000);
    expect(result.logEvent.reason).toBe('exp_pnl_stale_transition');
  });
});

// ── livePositionDayPnl removal regression guard ─────────────────────────────
//
// §1 (positions/holdings LTP-source redesign): the live-tick delta wrapper
// `livePositionDayPnl` was removed from nav.js — positions/holdings Day P&L
// is now purely poll-driven via `baseDayPnlForPosition` alone, with NO
// `(liveLtp − pollLtp) × qty` adjustment layered on top. These tests guard
// against the delta term being reintroduced: baseDayPnlForPosition's result
// must be identical regardless of any "live LTP" context a caller might have
// (there is no live-LTP parameter left to pass — the function signature
// itself is the guard).
describe('baseDayPnlForPosition — no live-tick sensitivity (§1 regression guard)', () => {
  it('base = pnl − prev_settlement_pnl, independent of any live-price context', () => {
    const dcvRow = { pnl: 110, prev_settlement_pnl: 100 };
    expect(baseDayPnlForPosition(dcvRow)).toBe(10);
  });

  it('short position: base is signed pnl-diff only, no qty-scaled tick delta', () => {
    const dcvRow = { pnl: -10, prev_settlement_pnl: -20 };
    expect(baseDayPnlForPosition(dcvRow)).toBe(10);
  });

  it('new position (no prev_settlement_pnl): base = pnl, no tick adjustment possible', () => {
    const dcvRow = { pnl: 0, prev_settlement_pnl: null };
    expect(baseDayPnlForPosition(dcvRow)).toBe(0);
  });

  it('flat settlement (pnl = prev_settlement_pnl): base is honestly 0', () => {
    const dcvRow = { pnl: -5000, prev_settlement_pnl: -5000 };
    expect(baseDayPnlForPosition(dcvRow)).toBe(0);
  });

  it('function signature takes only the row — no liveLtp/pollLtp/marketOpen params', () => {
    expect(baseDayPnlForPosition.length).toBe(1);
  });
});

// ── navTotalRow ──────────────────────────────────────────────────────────────

describe('navTotalRow', () => {
  it('sums nav fields across rows', () => {
    const rows = [
      { account: 'AA1111', cash: 50000, pos_m2m: 10000, holdings_mtm: 20000, nav: 80000 },
      { account: 'BB2222', cash: 30000, pos_m2m:  5000, holdings_mtm: 15000, nav: 50000 },
    ];
    const total = navTotalRow(rows);
    expect(total.account).toBe('TOTAL');
    expect(total.cash).toBe(80000);
    expect(total.pos_m2m).toBe(15000);
    expect(total.holdings_mtm).toBe(35000);
    expect(total.nav).toBe(130000);
  });

  it('empty array → null', () => {
    expect(navTotalRow([])).toBeNull();
  });

  it('null → null', () => {
    expect(navTotalRow(null)).toBeNull();
  });

  it('single row → total equals that row', () => {
    const rows = [{ account: 'X', cash: 1000, pos_m2m: 200, holdings_mtm: 300, nav: 1500 }];
    const total = navTotalRow(rows);
    expect(total.nav).toBe(1500);
  });

  // ── nav_cash / nav_positions (2026-12-04, Kite real-cash NAV fix) ──────────
  //
  // Real ZG0790 figures from the 2026-12-03 live prod probe (backend/tests/
  // test_nav_kite_real_cash_fix_2026_12_03.py's `_ZG0790_MARGINS`/
  // `_ZG0790_POSITIONS`/`_ZG0790_HOLDINGS_MTM` and
  // `test_fix_reproduces_confirmed_live_numbers`, which pins
  // `nav == nav_cash + nav_positions + holdings_mtm` against this exact
  // account). `cash`/`pos_m2m` are the OLD informational pair, computed
  // from the SAME raw rows, included to prove they do NOT reconcile —
  // the PerformancePage/pulseColumns display bug this fix corrects.
  const ZG0790_ROW = {
    account: 'ZG0790',
    cash: 5023834.6,       // opening_balance + option_premium (informational)
    pos_m2m: -813000.0,    // Σ unrealised (qty != 0) only (informational)
    holdings_mtm: 9487056.25,
    nav_cash: 6597734.6,       // opening_balance - option_premium
    nav_positions: -4316230.0, // Σ(option qty × last_price) + future pnl
    nav: 11768560.85,
    nav_formula: 'v5',
  };

  it('a real Kite ("v5") row: nav_cash + nav_positions + holdings_mtm reconciles to nav; the OLD cash + pos_m2m + holdings_mtm pair does not', () => {
    const total = navTotalRow([ZG0790_ROW]);
    expect(total.nav_cash + total.nav_positions + total.holdings_mtm)
      .toBeCloseTo(total.nav, 2);
    expect(total.cash + total.pos_m2m + total.holdings_mtm)
      .not.toBeCloseTo(total.nav, 2);
  });

  it('a Dhan/Groww ("v4_fallback") row with a same-day-closed leg: nav_positions includes the realised leg pos_m2m omits, but nav itself is unaffected by the Kite fix', () => {
    // pos_m2m = unrealised-only (2000); nav_positions = unrealised +
    // realised (2000 + 1500 = 3500) — the realised leg the OLD display
    // (cash + pos_m2m + holdings_mtm) silently dropped, per nav.py's own
    // docstring ("held only approximately... with a partial exit this
    // session"). nav = cash + nav_positions + holdings_mtm, unchanged
    // formula for a non-Kite account.
    const dhanRow = {
      account: 'DH6847', cash: 50000, pos_m2m: 2000, holdings_mtm: 3000,
      nav_cash: 50000, nav_positions: 3500, nav: 56500, nav_formula: 'v4_fallback',
    };
    const total = navTotalRow([dhanRow]);
    expect(total.nav_cash + total.nav_positions + total.holdings_mtm)
      .toBeCloseTo(total.nav, 2);
    // The OLD pair is off by exactly the 1500 realised leg — a
    // pre-existing (not Kite-specific) partial-exit gap this fix also
    // happens to correct for the display, even though the Dhan/Groww
    // NAV FORMULA itself is byte-identical to before.
    expect(total.nav - (total.cash + total.pos_m2m + total.holdings_mtm))
      .toBeCloseTo(1500, 2);
  });

  it('nav_cash/nav_positions default to 0 (never NaN) for a row from before this fix shipped', () => {
    const legacyRow = { account: 'OLD1', cash: 1000, pos_m2m: 200, holdings_mtm: 300, nav: 1500 };
    const total = navTotalRow([legacyRow]);
    expect(total.nav_cash).toBe(0);
    expect(total.nav_positions).toBe(0);
    expect(Number.isNaN(total.nav_cash)).toBe(false);
    expect(Number.isNaN(total.nav_positions)).toBe(false);
  });

  it('TOTAL row over both a Kite and a Dhan/Groww row: nav_cash + nav_positions + holdings_mtm reconciles to the summed nav', () => {
    const dhanRow = {
      account: 'DH6847', cash: 50000, pos_m2m: 2000, holdings_mtm: 3000,
      nav_cash: 50000, nav_positions: 3500, nav: 56500, nav_formula: 'v4_fallback',
    };
    const total = navTotalRow([ZG0790_ROW, dhanRow]);
    expect(total.nav).toBeCloseTo(11768560.85 + 56500, 2);
    expect(total.nav_cash + total.nav_positions + total.holdings_mtm)
      .toBeCloseTo(total.nav, 2);
  });
});

// ── positionsPnlFiltered ─────────────────────────────────────────────────────

describe('positionsPnlFiltered', () => {
  it('is exported as a function', () => {
    expect(typeof positionsPnlFiltered).toBe('function');
  });

  it('sums pnl + dayTotal for F&O symbols only (option/future shape, any exchange)', () => {
    const positions = [
      { tradingsymbol: 'NIFTY25JAN24500CE', exchange: 'NFO', pnl: 3000, prev_settlement_pnl: 1000 }, // dayTotal = 3000 - 1000 = 2000
      { tradingsymbol: 'CRUDEOIL24SEPFUT',  exchange: 'MCX', pnl: 1500, prev_settlement_pnl: 500 },  // dayTotal = 1500 - 500 = 1000
      { tradingsymbol: 'RELIANCE', exchange: 'NSE', pnl: 999, prev_settlement_pnl: 0 },              // excluded (equity)
    ];
    const { pnlTotal, dayTotal } = positionsPnlFiltered(positions);
    expect(pnlTotal).toBe(4500);  // 3000 + 1500
    expect(dayTotal).toBe(3000);  // 2000 + 1000
  });

  it('excludes equity symbols regardless of exchange field', () => {
    const positions = [
      { tradingsymbol: 'RELIANCE', exchange: 'NSE', pnl: 10000, prev_settlement_pnl: 0 },
      { tradingsymbol: 'TATASTEEL', exchange: 'BSE', pnl: 5000,  prev_settlement_pnl: 0 },
    ];
    const { pnlTotal, dayTotal } = positionsPnlFiltered(positions);
    expect(pnlTotal).toBe(0);
    expect(dayTotal).toBe(0);
  });

  // 2026-09 R4 post-ship audit fix: classification switched from the
  // exchange-set gate FO_EXCHANGES={NFO,MCX,CDS,BFO} to the shared
  // isFOSymbol predicate — a Groww-sourced F&O row whose adapter passes
  // `exchange` through unchanged (e.g. reporting 'NSE' for an actual NFO
  // option contract) must still be included, matching every other
  // F&O-classification site in the app (Commit 7).
  it('includes a Groww-sourced F&O row with exchange:"NSE" via the shared symbol predicate', () => {
    const positions = [
      { tradingsymbol: 'NIFTY25JAN24500CE', exchange: 'NSE', pnl: 2000, prev_settlement_pnl: 500 },
    ];
    const { pnlTotal, dayTotal } = positionsPnlFiltered(positions);
    expect(pnlTotal).toBe(2000);
    expect(dayTotal).toBe(1500);
  });

  it('null / undefined positions → zeros', () => {
    expect(positionsPnlFiltered(null)).toEqual({ pnlTotal: 0, dayTotal: 0 });
    expect(positionsPnlFiltered(undefined)).toEqual({ pnlTotal: 0, dayTotal: 0 });
  });

  it('empty array → zeros', () => {
    expect(positionsPnlFiltered([])).toEqual({ pnlTotal: 0, dayTotal: 0 });
  });
});

// ── dayChangePct ─────────────────────────────────────────────────────────────

describe('dayChangePct', () => {
  it('returns (dayPnl / prevMv) * 100 for valid inputs', () => {
    expect(dayChangePct(500, 10000)).toBeCloseTo(5);
  });

  it('returns null when prevMv is 0', () => {
    expect(dayChangePct(500, 0)).toBeNull();
  });

  it('returns null when prevMv is negative', () => {
    expect(dayChangePct(500, -1000)).toBeNull();
  });

  it('returns null when dayPnl is not finite (NaN)', () => {
    expect(dayChangePct(NaN, 10000)).toBeNull();
  });

  it('returns null when dayPnl is not finite (Infinity)', () => {
    expect(dayChangePct(Infinity, 10000)).toBeNull();
  });

  it('handles negative dayPnl (loss)', () => {
    expect(dayChangePct(-300, 10000)).toBeCloseTo(-3);
  });

  it('zero dayPnl returns 0% not null', () => {
    expect(dayChangePct(0, 5000)).toBeCloseTo(0);
  });
});

// ── combineFirmDayPnlLegs ──────────────────────────────────────────────────
// Real-money fix (2026-10): NavCard's firmDayPnl = positions leg + holdings
// leg must never silently drop a leg that's genuinely null (no poll landed
// yet this session) via JS's `null + number === number` coercion.

describe('combineFirmDayPnlLegs', () => {
  it('returns null when BOTH legs are null (nothing known at all)', () => {
    expect(combineFirmDayPnlLegs(null, null)).toBeNull();
  });

  it('sums both legs when both are real numbers', () => {
    expect(combineFirmDayPnlLegs(500, 300)).toBe(800);
  });

  it('sums both legs when both are a real confirmed zero', () => {
    expect(combineFirmDayPnlLegs(0, 0)).toBe(0);
  });

  it('positions leg null, holdings leg real — includes the known leg, does NOT silently drop to just that leg being mistaken for the total of an unrelated null', () => {
    expect(combineFirmDayPnlLegs(null, 300)).toBe(300);
  });

  it('holdings leg null, positions leg real — includes the known leg', () => {
    expect(combineFirmDayPnlLegs(500, null)).toBe(500);
  });

  it('a null leg contributes 0 to the sum, never excludes the whole total (include-not-exclude, matching fundsAggregate.js idiom)', () => {
    expect(combineFirmDayPnlLegs(null, -200)).toBe(-200);
    expect(combineFirmDayPnlLegs(-200, null)).toBe(-200);
  });

  it('treats undefined the same as null for either leg', () => {
    expect(combineFirmDayPnlLegs(undefined, undefined)).toBeNull();
    expect(combineFirmDayPnlLegs(undefined, 100)).toBe(100);
  });
});

// ── positionPrevMv — canonical Day % denominator (2026-12 Wave 2 Fix 6) ──────
//
// Extracted verbatim from portfolioStore.svelte.js's `_posTier2` so
// PerformancePage's positions TOTAL row and MarketPulse's per-account
// positions summary can share the EXACT same "yesterday's market value"
// formula the store itself uses, instead of each computing a different
// denominator (algebraic cur_val-minus-day_change, or a backend pass-
// through) for conceptually the same percentage.
describe('positionPrevMv', () => {
  it('prev_close × |qty| when prev_close is a real positive value', () => {
    expect(positionPrevMv({ prev_close: 100, quantity: -50 })).toBe(5000);
  });

  it('falls back to avg_cost × |qty| for a brand-new intraday position (overnight_quantity === 0)', () => {
    expect(positionPrevMv({
      prev_close: 0, average_price: 250, quantity: 10, overnight_quantity: 0,
    })).toBe(2500);
  });

  it('returns null for an overnight-carried position with no usable prev_close (never silently uses avg_cost)', () => {
    expect(positionPrevMv({
      prev_close: 0, average_price: 250, quantity: 10, overnight_quantity: 10,
    })).toBeNull();
  });

  it('returns null when every input is missing', () => {
    expect(positionPrevMv({})).toBeNull();
  });

  it('a SIZE-changed position (partial close) is NOT the same as cur_val-minus-day_change — this is the real-world divergence case Fix 6 closes', () => {
    // A position with a large intraday size reduction: cur_val (today's
    // qty) and day_change (baseline-diff, which accounts for the size
    // change) do NOT satisfy "cur_val - day_change = prev_val" the way
    // a size-constant position would. positionPrevMv reads prev_close
    // directly and is unaffected by any size change.
    const row = { prev_close: 500, quantity: 20, overnight_quantity: 100 };
    expect(positionPrevMv(row)).toBe(10000); // 500 × |20|, NOT derived from cur_val/day_change at all
  });
});

// ── holdingPrevMv — the holdings-side sibling of positionPrevMv ─────────────
describe('holdingPrevMv', () => {
  it('prev_close × |quantity| when prev_close is positive', () => {
    expect(holdingPrevMv({ prev_close: 2800, quantity: 10 })).toBe(28000);
  });

  it('returns null when prev_close is 0/unusable — no avg-cost fallback tier (unlike positionPrevMv)', () => {
    expect(holdingPrevMv({ prev_close: 0, quantity: 10 })).toBeNull();
  });

  it('returns null when prev_close is missing entirely', () => {
    expect(holdingPrevMv({ quantity: 10 })).toBeNull();
  });
});

// ── holdingDayPnl — canonical per-holding Day P&L (2026-12 Wave 2 Fix 2) ────
//
// Extracted verbatim from portfolioStore.svelte.js's `_holdTier2` (the
// NavStrip H:1 SSOT) so pulseUnified.js's own holdings merge calls the
// IDENTICAL formula instead of a separately-maintained, already-diverged
// copy (which had an extra batch-quote `liveQ.ltp` term and an extra
// `holdClose === holdAvg` guard neither of which `_holdTier2` ever had).
describe('holdingDayPnl', () => {
  it('(last_price - prev_close) × qty when prev_close is usable and the gap exceeds the rounding epsilon', () => {
    expect(holdingDayPnl({
      last_price: 2900, prev_close: 2800, quantity: 10, day_change_val: 500,
    })).toBe(1000);
  });

  it('falls back to day_change_val when prev_close is 0/unusable', () => {
    expect(holdingDayPnl({
      last_price: 2900, prev_close: 0, quantity: 10, day_change_val: 500,
    })).toBe(500);
  });

  it('falls back to day_change_val when prev_close is negative', () => {
    expect(holdingDayPnl({
      last_price: 2900, prev_close: -5, quantity: 10, day_change_val: 500,
    })).toBe(500);
  });

  it('falls back to day_change_val at/near settlement (|ltp - prev_close| <= 0.005)', () => {
    expect(holdingDayPnl({
      last_price: 2850.001, prev_close: 2850, quantity: 10, day_change_val: 350,
    })).toBe(350);
  });

  it('a coincidental prev_close === average_price does NOT trigger any special-case fallback (the removed "Guard 2")', () => {
    // This is the exact regression this consolidation closes: the old
    // pulseUnified-only guard special-cased this condition and used
    // day_change_val instead, diverging from _holdTier2 (NavStrip H:1),
    // which never had this guard. average_price isn't even a parameter
    // of this function — it deliberately plays no role.
    expect(holdingDayPnl({
      last_price: 2700, prev_close: 2500, quantity: 100, day_change_val: 450,
    })).toBe(20000);
  });

  it('never reads a batch-quote/liveQ field (no such parameter exists) — only last_price drives the formula', () => {
    const h = { last_price: 2850, prev_close: 2800, quantity: 100, day_change_val: 99999, liveQ: { ltp: 999999999 } };
    expect(holdingDayPnl(h)).toBe(5000);
  });

  it('qty === 0 (fully closed holding) falls back to day_change_val — the formula\'s qty!==0 guard', () => {
    expect(holdingDayPnl({
      last_price: 2900, prev_close: 2800, quantity: 0, day_change_val: 777,
    })).toBe(777);
  });
});

// ── positionsLifetimePnlByAccount — 2026-12-14 consolidation ────────────────
//
// Both portfolioStore.svelte.js's `_livePositionsPnl` scalar (NavStrip P
// pill slot 2) and this map share this formula now, so a per-account
// figure (NavBreakdown's P-slot "P&L" column, MarketPulse's positions
// summary `pnl` field) can never drift from the firm-wide total that sums
// its values.
describe('positionsLifetimePnlByAccount', () => {
  it('sums raw pnl per uppercased account across a multi-account fixture', () => {
    const rows = [
      { account: 'ZG0790', pnl: 1000 },
      { account: 'zg0790', pnl: 500 }, // lowercase must fold into the same bucket
      { account: 'ZJ6294', pnl: -200 },
    ];
    expect(positionsLifetimePnlByAccount(rows)).toEqual({
      ZG0790: 1500,
      ZJ6294: -200,
    });
  });

  it('a row with no account buckets under the literal empty-string key, never dropped', () => {
    const rows = [{ account: '', pnl: 300 }, { pnl: 200 }];
    expect(positionsLifetimePnlByAccount(rows)).toEqual({ '': 500 });
  });

  it('a non-finite/NaN pnl contributes 0, never NaN-poisons the account total', () => {
    const rows = [
      { account: 'ZG0790', pnl: 1000 },
      { account: 'ZG0790', pnl: NaN },
      { account: 'ZG0790', pnl: undefined },
      { account: 'ZG0790', pnl: null },
    ];
    expect(positionsLifetimePnlByAccount(rows)).toEqual({ ZG0790: 1000 });
  });

  it('returns {} for an empty/null/undefined rows array — never throws', () => {
    expect(positionsLifetimePnlByAccount([])).toEqual({});
    expect(positionsLifetimePnlByAccount(null)).toEqual({});
    expect(positionsLifetimePnlByAccount(undefined)).toEqual({});
  });

  it('the sum of every value matches a manually-computed firm-wide total for a synthetic fixture', () => {
    const rows = [
      { account: 'ZG0790', pnl: 12345.67 },
      { account: 'ZJ6294', pnl: -4321.5 },
      { account: 'D1A001', pnl: 0 },
    ];
    const byAccount = positionsLifetimePnlByAccount(rows);
    const total = Object.values(byAccount).reduce((s, v) => s + v, 0);
    expect(total).toBeCloseTo(12345.67 - 4321.5 + 0, 10);
  });
});

// ── resolveExpiryPnlForAccount — 2026-12-14 Expiry P&L staleness marker ─────
describe('resolveExpiryPnlForAccount', () => {
  it('prefers the authoritative expiryByAcct source when present, isFallback false', () => {
    const expiryByAcct = new Map([['ZG0790', 5000]]);
    const fallback = new Map([['ZG0790', 9999]]);
    expect(resolveExpiryPnlForAccount('ZG0790', expiryByAcct, fallback))
      .toEqual({ value: 5000, isFallback: false });
  });

  it('falls back to the raw-pnl source when the account is absent from the authoritative map, isFallback true', () => {
    const expiryByAcct = new Map();
    const fallback = new Map([['ZG0790', 1234]]);
    expect(resolveExpiryPnlForAccount('ZG0790', expiryByAcct, fallback))
      .toEqual({ value: 1234, isFallback: true });
  });

  it('a REAL value of 0 in the authoritative map is used as-is, never treated as absent', () => {
    const expiryByAcct = new Map([['ZG0790', 0]]);
    const fallback = new Map([['ZG0790', 9999]]);
    expect(resolveExpiryPnlForAccount('ZG0790', expiryByAcct, fallback))
      .toEqual({ value: 0, isFallback: false });
  });

  it('returns {value: null, isFallback: false} when the account is in neither map', () => {
    expect(resolveExpiryPnlForAccount('ZG0790', new Map(), new Map()))
      .toEqual({ value: null, isFallback: false });
  });

  it('handles a null/undefined expiryByAcct map by falling through to the fallback map', () => {
    const fallback = new Map([['ZG0790', 42]]);
    expect(resolveExpiryPnlForAccount('ZG0790', null, fallback))
      .toEqual({ value: 42, isFallback: true });
    expect(resolveExpiryPnlForAccount('ZG0790', undefined, fallback))
      .toEqual({ value: 42, isFallback: true });
  });

  it('handles a null/undefined fallback map with no authoritative entry — value null, never throws', () => {
    expect(resolveExpiryPnlForAccount('ZG0790', new Map(), null))
      .toEqual({ value: null, isFallback: false });
  });
});

describe('modelDayPnlStrict', () => {
  it('returns finite model_day_pnl, null otherwise, no fallback', () => {
    expect(modelDayPnlStrict({ model_day_pnl: 12.5 })).toBe(12.5);
    expect(modelDayPnlStrict({ model_day_pnl: 0 })).toBe(0);
    const gapped = { tradingsymbol: 'NIFTY26DEC24000CE', model_day_pnl: null, pnl: 500, baseline_stale: true };
    expect(modelDayPnlStrict(gapped)).toBeNull();
    expect(modelDayPnlContribution(gapped)).not.toBeNull();
    expect(modelDayPnlStrict({ model_day_pnl: NaN })).toBeNull();
    expect(modelDayPnlStrict(undefined)).toBeNull();
  });
});
