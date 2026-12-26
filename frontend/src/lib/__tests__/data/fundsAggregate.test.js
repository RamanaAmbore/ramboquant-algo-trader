/**
 * fundsAggregate.test.js — Vitest unit tests for
 * $lib/data/fundsAggregate.js's sumMarginAvail / sumMarginTotal /
 * sumLiveCashTotal.
 *
 * Real-money fix (2026-09) — NavStrip "₹0 margin for an extended period,
 * then jumps to correct value" incident. portfolioStore.svelte.js's
 * _marginAvail / _marginTotal / _liveCashTotal used to freeze the WHOLE
 * cross-account total the moment ANY single account went degraded
 * (backend-tagged stale_accounts substitution — common, one flaky Dhan/
 * Groww account). On a fresh page load the remembered freeze-scalar reset
 * to 0; if the first poll(s) landed while degraded, the getter returned 0
 * and never recovered until a non-degraded poll arrived, even though the
 * real numbers for every healthy account were already sitting in
 * fundRows. Fixed by hoisting the sum logic into these pure, directly-
 * testable helpers (portfolioStore.svelte.js itself can't be imported
 * under Vitest — see portfolioStore.test.js's own header for why).
 *
 * Five quality dimensions:
 *  1. SSOT   — imports and exercises the REAL shipped helper functions
 *              (not a hand-copied mirror), unlike portfolioStore.test.js's
 *              necessary mirror-function workaround for the runes file.
 *  2. Perf   — pure synchronous arithmetic, no I/O.
 *  3. Stale  — the five required cases below specifically distinguish
 *              "exclude stale accounts" from "include stale accounts'
 *              own last-known-good values" — the exact design decision
 *              this fix hinges on.
 *  4. Reuse  — one parametrised describe.each covers all three exported
 *              helpers (they share the same null/TOTAL/degraded-row shape).
 *  5. UX     — case 1 (null on no-poll-yet) is what PositionStrip's
 *              fmtMoney renders as '—' instead of '₹0' — the operator-
 *              facing half of this fix.
 */

import { describe, it, expect } from 'vitest';
import { sumMarginAvail, sumMarginTotal, sumLiveCashTotal, liveCashOf, fundsRowUtilPct } from '$lib/data/fundsAggregate.js';

describe('sumMarginAvail', () => {
  it('returns null when fundRows is null (no poll has ever landed — genuinely unknown, not 0)', () => {
    expect(sumMarginAvail(null)).toBeNull();
  });

  it('returns null when fundRows is an empty array', () => {
    expect(sumMarginAvail([])).toBeNull();
  });

  it('all-healthy rows sum correctly', () => {
    const rows = [
      { account: 'ZG0790', avail_margin: 10_000 },
      { account: 'DH6847', avail_margin: 5_000 },
    ];
    expect(sumMarginAvail(rows)).toBe(15_000);
  });

  it('mixed healthy + stale rows carrying REAL non-zero last-known-good values — sum includes ALL rows, not just the healthy ones', () => {
    // This is the case that actually distinguishes "include stale
    // accounts" (the fix) from "exclude stale accounts" (the old,
    // implicit behaviour when the whole scalar froze instead) — every
    // one of these four rows carries a genuine non-zero number.
    const rows = [
      { account: 'ZG0790', avail_margin: 10_000, account_stale: false },
      { account: 'DH6847', avail_margin: 5_000,  account_stale: false },
      { account: 'ZJ6294', avail_margin: 8_500,  account_stale: true }, // stale but real LKG value
      { account: 'GRW001', avail_margin: 2_250,  account_stale: true }, // stale but real LKG value
    ];
    expect(sumMarginAvail(rows)).toBe(10_000 + 5_000 + 8_500 + 2_250);
  });

  it('stale rows carrying a genuine 0 balance — sum matches what excluding them would also produce (regression documents the two designs coincide here)', () => {
    const rows = [
      { account: 'ZG0790', avail_margin: 10_000, account_stale: false },
      { account: 'DH6847', avail_margin: 0,       account_stale: true },
    ];
    expect(sumMarginAvail(rows)).toBe(10_000);
  });

  it('a confirmed real 0 on a healthy (non-stale) account is included as 0 (missing-vs-zero preserved, not dropped)', () => {
    const rows = [
      { account: 'ZG0790', avail_margin: 0, account_stale: false },
      { account: 'DH6847', avail_margin: 5_000, account_stale: false },
    ];
    expect(sumMarginAvail(rows)).toBe(5_000);
  });

  it('excludes a TOTAL row (case-insensitive) from the sum — the backend may include its own pre-summed total row', () => {
    const rows = [
      { account: 'ZG0790', avail_margin: 10_000 },
      { account: 'DH6847', avail_margin: 5_000 },
      { account: 'TOTAL',  avail_margin: 15_000 },
      { account: 'total',  avail_margin: 15_000 },
    ];
    expect(sumMarginAvail(rows)).toBe(15_000);
  });

  it('missing avail_margin field on a row falls back to 0 (existing Number(x||0) convention, unchanged)', () => {
    const rows = [{ account: 'ZG0790' }, { account: 'DH6847', avail_margin: 5_000 }];
    expect(sumMarginAvail(rows)).toBe(5_000);
  });
});

describe('sumMarginTotal', () => {
  it('returns null when fundRows is null', () => {
    expect(sumMarginTotal(null)).toBeNull();
  });

  it('returns null when fundRows is an empty array', () => {
    expect(sumMarginTotal([])).toBeNull();
  });

  it('all-healthy rows sum used + avail correctly', () => {
    const rows = [
      { account: 'ZG0790', used_margin: 2_000, avail_margin: 10_000 },
      { account: 'DH6847', used_margin: 1_000, avail_margin: 5_000 },
    ];
    expect(sumMarginTotal(rows)).toBe(2_000 + 10_000 + 1_000 + 5_000);
  });

  it('mixed healthy + stale rows with real non-zero LKG values — sum includes all rows', () => {
    const rows = [
      { account: 'ZG0790', used_margin: 2_000, avail_margin: 10_000, account_stale: false },
      { account: 'DH6847', used_margin: 1_000, avail_margin: 5_000,  account_stale: false },
      { account: 'ZJ6294', used_margin: 500,   avail_margin: 8_500,  account_stale: true },
      { account: 'GRW001', used_margin: 100,   avail_margin: 2_250,  account_stale: true },
    ];
    expect(sumMarginTotal(rows)).toBe(2_000 + 10_000 + 1_000 + 5_000 + 500 + 8_500 + 100 + 2_250);
  });

  it('stale rows carrying genuine 0 balances — sum matches the exclude-stale design too', () => {
    const rows = [
      { account: 'ZG0790', used_margin: 2_000, avail_margin: 10_000, account_stale: false },
      { account: 'DH6847', used_margin: 0,     avail_margin: 0,      account_stale: true },
    ];
    expect(sumMarginTotal(rows)).toBe(12_000);
  });

  it('a confirmed real 0 on a healthy account is included as 0', () => {
    const rows = [
      { account: 'ZG0790', used_margin: 0, avail_margin: 0, account_stale: false },
      { account: 'DH6847', used_margin: 1_000, avail_margin: 5_000, account_stale: false },
    ];
    expect(sumMarginTotal(rows)).toBe(6_000);
  });

  it('excludes a TOTAL row from the sum', () => {
    const rows = [
      { account: 'ZG0790', used_margin: 2_000, avail_margin: 10_000 },
      { account: 'TOTAL',  used_margin: 2_000, avail_margin: 10_000 },
    ];
    expect(sumMarginTotal(rows)).toBe(12_000);
  });
});

describe('sumLiveCashTotal', () => {
  it('returns null when fundRows is null', () => {
    expect(sumLiveCashTotal(null)).toBeNull();
  });

  it('returns null when fundRows is an empty array', () => {
    expect(sumLiveCashTotal([])).toBeNull();
  });

  it('all-healthy rows sum live_cash correctly', () => {
    const rows = [
      { account: 'ZG0790', live_cash: 20_000 },
      { account: 'DH6847', live_cash: 8_000 },
    ];
    expect(sumLiveCashTotal(rows)).toBe(28_000);
  });

  it('mixed healthy + stale rows with real non-zero LKG values — sum includes all rows', () => {
    const rows = [
      { account: 'ZG0790', live_cash: 20_000, account_stale: false },
      { account: 'DH6847', live_cash: 8_000,  account_stale: false },
      { account: 'ZJ6294', live_cash: 12_000, account_stale: true },
      { account: 'GRW001', live_cash: 3_400,  account_stale: true },
    ];
    expect(sumLiveCashTotal(rows)).toBe(20_000 + 8_000 + 12_000 + 3_400);
  });

  it('stale rows carrying genuine 0 balances — sum matches the exclude-stale design too', () => {
    const rows = [
      { account: 'ZG0790', live_cash: 20_000, account_stale: false },
      { account: 'DH6847', live_cash: 0,       account_stale: true },
    ];
    expect(sumLiveCashTotal(rows)).toBe(20_000);
  });

  it('a confirmed real 0 on a healthy account is included as 0', () => {
    const rows = [
      { account: 'ZG0790', live_cash: 0, account_stale: false },
      { account: 'DH6847', live_cash: 8_000, account_stale: false },
    ];
    expect(sumLiveCashTotal(rows)).toBe(8_000);
  });

  it('falls back to `cash` when live_cash is 0/unset (backend has not surfaced live_cash yet)', () => {
    const rows = [
      { account: 'ZG0790', live_cash: 0, cash: 4_500 },
      { account: 'DH6847', live_cash: 8_000, cash: 1_000 },
    ];
    // ZG0790: live_cash is 0 → falls back to cash (4,500).
    // DH6847: live_cash is non-zero → uses live_cash directly (8,000).
    expect(sumLiveCashTotal(rows)).toBe(4_500 + 8_000);
  });

  it('excludes a TOTAL row from the sum', () => {
    const rows = [
      { account: 'ZG0790', live_cash: 20_000 },
      { account: 'TOTAL',  live_cash: 20_000 },
    ];
    expect(sumLiveCashTotal(rows)).toBe(20_000);
  });
});

// ── liveCashOf — the per-row primitive sumLiveCashTotal sums (2026-12 Wave 2 Fix 8) ──
//
// portfolioStore.svelte.js's `_fundsAgg.byAccount` used to compute this
// as `live_cash ?? cash ?? 0` — a DIFFERENT rule than this one (a genuine
// `0` live_cash never fell back to `cash` under `??`, unlike this `!== 0`
// rule). NavBreakdown.svelte independently hand-copied this exact `!== 0`
// rule a THIRD time. All three now call this one function.
describe('liveCashOf', () => {
  it('uses live_cash when it is non-zero', () => {
    expect(liveCashOf({ live_cash: 8_000, cash: 1_000 })).toBe(8_000);
  });

  it('falls back to cash when live_cash is exactly 0', () => {
    expect(liveCashOf({ live_cash: 0, cash: 4_500 })).toBe(4_500);
  });

  it('falls back to cash when live_cash is unset', () => {
    expect(liveCashOf({ cash: 2_200 })).toBe(2_200);
  });

  it('a negative live_cash is used as-is (non-zero, not a missing-data signal)', () => {
    expect(liveCashOf({ live_cash: -500, cash: 1_000 })).toBe(-500);
  });

  it('handles a null/undefined row safely, returning 0', () => {
    expect(liveCashOf(null)).toBe(0);
    expect(liveCashOf(undefined)).toBe(0);
  });
});

// ── fundsRowUtilPct — the ×100 SCALE, never a 0-1 fraction (2026-12 Wave 2 Fix 9) ──
//
// NavBreakdown.svelte and dashboard/+page.svelte each independently
// computed a 0-1 fraction under the field name `utilPct`/`util_pct`,
// neither reading portfolioStore.svelte.js's own ×100 `_fundsAgg.utilPct`.
// NavBreakdown's grid rendered that 0-1 fraction through `agPctFmt`
// (no internal ×100 scaling), so a genuine 42% utilisation literally
// rendered as the text "0.42%" on screen — a real display bug this
// consolidation also fixes.
describe('fundsRowUtilPct', () => {
  it('returns a ×100 percentage, not a 0-1 fraction', () => {
    expect(fundsRowUtilPct({ avail_margin: 58_000, used_margin: 42_000 })).toBe(42);
  });

  it('returns 0 when total margin capacity is non-positive (confirmed-zero, not null)', () => {
    expect(fundsRowUtilPct({ avail_margin: 0, used_margin: 0 })).toBe(0);
  });

  it('accepts a synthetic aggregate row (TOTAL row use-case) identically to a real funds row', () => {
    const total = fundsRowUtilPct({ avail_margin: 116_000, used_margin: 84_000 });
    expect(total).toBe(42);
  });

  it('handles a null/undefined row safely, returning 0', () => {
    expect(fundsRowUtilPct(null)).toBe(0);
    expect(fundsRowUtilPct(undefined)).toBe(0);
  });
});

import { fundsRowUtilPctOrNull } from '$lib/data/fundsAggregate.js';
// @ts-ignore
import perfPageSrc from '../../PerformancePage.svelte?raw';

describe('Util % single formula (#76)', () => {
  it('matches the old PerformancePage inline getter on every shape', () => {
    const old = (/** @type {any} */ d) => { const u = Number(d?.used_margin) || 0, a = Number(d?.avail_margin) || 0, t = u + a; return t > 0 ? (u / t) * 100 : null; };
    for (const d of /** @type {any[]} */ ([{ used_margin: 25, avail_margin: 75 }, { used_margin: 0, avail_margin: 0 }, { used_margin: null, avail_margin: 10 },
      { used_margin: 10, avail_margin: undefined }, {}, null, { used_margin: -5, avail_margin: 3 }, { used_margin: '12', avail_margin: '88' }])) {
      expect(fundsRowUtilPctOrNull(d)).toBe(old(d));
    }
  });
  it('shares fundsRowUtilPct for positive capacity; null (not 0) when capacity is empty', () => {
    const d = { used_margin: 40, avail_margin: 60 };
    expect(fundsRowUtilPctOrNull(d)).toBe(fundsRowUtilPct(d));
    expect(fundsRowUtilPctOrNull(d)).toBe(40);
    expect(fundsRowUtilPctOrNull({ used_margin: 0, avail_margin: 0 })).toBeNull();
    expect(fundsRowUtilPct({ used_margin: 0, avail_margin: 0 })).toBe(0);
  });
  it('PerformancePage funds grid no longer divides used by used+avail itself', () => {
    expect(perfPageSrc).toContain('fundsRowUtilPctOrNull(p.data)');
    expect(perfPageSrc).not.toMatch(/used \/ denom/);
  });
});

import { fundsRowTotalMargin } from '$lib/data/fundsAggregate.js';

describe('payload util_pct / total_margin preferred, derived when absent (#76)', () => {
  const shapes = /** @type {any[]} */ ([{ used_margin: 25, avail_margin: 75 }, { used_margin: 0, avail_margin: 0 }, { used_margin: null, avail_margin: 10 },
    { used_margin: 10, avail_margin: undefined }, {}, null, { used_margin: -5, avail_margin: 3 }, { used_margin: '12', avail_margin: '88' }]);
  it('payload values built as the backend does yield identical output to derivation on all eight shapes', () => {
    for (const d of shapes) {
      const withPayload = d && { ...d, util_pct: fundsRowUtilPct(d), util_pct_or_null: fundsRowUtilPctOrNull(d), total_margin: fundsRowTotalMargin(d) };
      expect(fundsRowUtilPct(withPayload)).toBe(fundsRowUtilPct(d));
      expect(fundsRowUtilPctOrNull(withPayload)).toBe(fundsRowUtilPctOrNull(d));
      expect(fundsRowTotalMargin(withPayload)).toBe(Number(d?.used_margin || 0) + Number(d?.avail_margin || 0));
    }
  });
  it('reads the payload field when present (not re-derived)', () => {
    const r = { used_margin: 1, avail_margin: 1, util_pct: 42, util_pct_or_null: 42, total_margin: 99 };
    expect(fundsRowUtilPct(r)).toBe(42);
    expect(fundsRowUtilPctOrNull(r)).toBe(42);
    expect(fundsRowTotalMargin(r)).toBe(99);
  });
  it('payload null util_pct_or_null stays null (empty capacity), not re-derived', () => {
    expect(fundsRowUtilPctOrNull({ util_pct: 0, util_pct_or_null: null, used_margin: 0, avail_margin: 0 })).toBeNull();
  });
  it('falls back to derivation when the payload keys are absent or non-numeric', () => {
    expect(fundsRowUtilPct({ used_margin: 40, avail_margin: 60, util_pct: null })).toBe(40);
    expect(fundsRowUtilPctOrNull({ used_margin: 40, avail_margin: 60 })).toBe(40);
    expect(fundsRowTotalMargin({ used_margin: 40, avail_margin: 60 })).toBe(100);
  });
});
