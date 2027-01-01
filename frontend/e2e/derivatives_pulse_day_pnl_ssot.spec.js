/**
 * derivatives_pulse_day_pnl_ssot.spec.js
 *
 * Regression guard for the SSOT violation (2026-07-04): /pulse Positions grid
 * showed correct Day P&L for CRUDEOIL while /admin/derivatives Snapshot showed 0.
 *
 * Original root cause: Pulse applied a live-LTP recompute (livePositionDayPnl) rescuing
 * the MCX stale-ticker fingerprint (last_price === close_price → day_change_val=0).
 * Derivatives' per-leg logic called only baseDayPnlForPosition with no live rescue.
 *
 * Fix (2026-07-04): livePositionDayPnl extracted to nav.js SSOT; both surfaces now
 * call it, normalising field names from raw broker (Pulse) and candidate rows (Derivatives).
 *
 * Fix (2026-09-07): candidatesDayPnl (payoff overlay DAY P&L) replaced per-leg
 * livePositionDayPnl recompute with direct positionsDayPnlStore / holdingsDayPnlStore
 * lookups — the same stores NavStrip P1 reads. This eliminates the SSOT gap where
 * overlay DAY P&L and NavStrip P1 diverged for the same enabled legs.
 *
 * Fix (2026-09-08): candidatesDayPnl reverted from positionsDayPnlStore/holdingsDayPnlStore
 * lookups back to per-row helper (_candDayPnl), with a _lastCandidatesDayPnl stale-cache guard.
 * Root cause of regression: positionsDayPnlStore.byKey returns _pulseByKey ?? _store.byKey;
 * if _pulseByKey was set from a prior MarketPulse visit but didn't include CRUDEOIL/GOLDM
 * (closed/filtered positions), lookups returned undefined → 0. _candDayPnl operates on
 * the raw candidate row's own qty + LTP fields and is unaffected by filter state.
 * OptionsPayoff guard `dayPnl != null` stays — flat-day (0) renders correctly.
 *
 * Fix (2026-09-24): Day P&L formula redesign — atomic `current_total_profit − base_pnl`
 * replaces branchy Case-override logic. _lastCandidatesDayPnl changed from $state() to plain
 * JSDoc type (Svelte 5 rule: don't write $state inside $derived).
 *
 * Fix (item-1/§1, supersedes the 2026-07-04/09-07/09-08 fixes above):
 * `livePositionDayPnl` (baseline-diff + live-tick delta) was removed entirely —
 * positions/holdings Day P&L is now purely poll-driven, no live-tick term
 * anywhere. `_candDayPnl` (derivatives page) and `mergePositionRows`
 * (pulseUnified.js) both now delegate directly to `baseDayPnlForPosition`,
 * with no `untrack(getSnapshot(...))` code path left (nothing left to
 * throttle-guard — there's no live-tick read at all). Both surfaces still
 * converge on the same number by construction since they call the same
 * poll-only helper.
 *
 * Quality dimensions checked:
 *   SSOT   — candidatesDayPnl uses _candDayPnl per row (not store lookups that can
 *            return undefined for filtered-out symbols); _candDayPnl and
 *            pulseUnified.js's mergePositionRows both delegate to baseDayPnlForPosition
 *   Perf   — no XHR budget regression on Pulse cold-load
 *   Stale  — _lastCandidatesDayPnl caches last non-empty value to bridge 5s poll gaps;
 *            no inline Day P&L computation remaining in consumers; livePositionDayPnl
 *            confirmed absent (removed by §1)
 *   Reuse  — baseDayPnlForPosition is the sole SSOT function (no separate live-tick variant)
 *   UX     — DAY P&L row in payoff overlay renders for flat days (dayPnl=0 no longer hidden)
 */

import { FUTURE_EXPIRY } from './fixtures/futureExpiry.js';
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi, optionRow } from './fixtures/derivMock.js';
// Deterministic: cached auth token + a mocked two-root book (NIFTY, and CRUDEOIL on MCX with a
// non-zero Day P&L baseline) + resolved quotes. The live-book version skipped whenever the
// operator held no CRUDEOIL, and its login rate-limited (429).
async function armBook(page) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  const rich = (o) => optionRow({ ...o, extra: { prev_settlement_pnl: 100, baseline_stale: false, ...(o.extra || {}) } });
  await mockDerivativesApi(page, {
    rows: [
      rich({ symbol: 'NIFTY26DEC25000CE', qty: -2, avgCost: 150, ltp: 120 }),
      rich({ symbol: 'CRUDEOIL26DEC5000CE', qty: -2, avgCost: 200, ltp: 180, exchange: 'MCX' }),
    ],
    items: [
      { s: 'NIFTY26DEC25000CE', e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: FUTURE_EXPIRY, k: 25000 },
      { s: 'CRUDEOIL26DEC5000CE', e: 'MCX', t: 'CE', ls: 100, ts: 0.1, u: 'CRUDEOIL', x: FUTURE_EXPIRY, k: 5000 },
    ],
  });
  // Pulse (unlike Derivatives) reads the watchlist LIST as a bare array and movers as an object;
  // the shared derivMock answers with the Derivatives shape, so override both for this spec.
  await page.route(/\/api\/watchlist\/?(\?.*)?$/, (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
  });
  await page.route('**/api/watchlist/movers**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ gainers: [], losers: [], rows: [], items: [] }) });
  });
  await page.route('**/api/quote/batch', async (route) => {
    let keys = [];
    try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
    const items = keys.map((k) => {
      const [exchange, tradingsymbol] = String(k).split(':');
      return { exchange, tradingsymbol, ltp: /CRUDE/.test(k) ? 5100 : 25200, close: /CRUDE/.test(k) ? 5000 : 25000 };
    });
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
  });
}

import * as fs from 'fs';
import * as path from 'path';
import { readOptionsPayoffSource } from './fixtures/optionsPayoffSource.js';

const BASE = '';

const DERIV_SRC = path.resolve(
  process.cwd(),
  'src/routes/(algo)/admin/derivatives/+page.svelte'
);
const PULSE_SRC = path.resolve(
  process.cwd(),
  'src/lib/data/pulseUnified.js'
);
const NAV_SRC = path.resolve(
  process.cwd(),
  'src/lib/data/nav.js'
);
const PAYOFF_SRC = path.resolve(
  process.cwd(),
  'src/lib/OptionsPayoff.svelte'
);

// ── Static SSOT checks ────────────────────────────────────────────────────────

test('SSOT: baseDayPnlForPosition is defined and exported from nav.js; livePositionDayPnl no longer exists (§1)', () => {
  const src = fs.readFileSync(NAV_SRC, 'utf8');
  expect(
    src.includes('export function baseDayPnlForPosition('),
    'nav.js must export baseDayPnlForPosition as the canonical poll-only Day P&L helper'
  ).toBe(true);
  // livePositionDayPnl (baseline-diff + live-tick delta) was removed
  // entirely by §1 — positions/holdings Day P&L is purely poll-driven now,
  // with no separate live-tick-rescue function left to reintroduce.
  expect(
    /\blivePositionDayPnl\b/.test(src),
    'nav.js must NOT define/reference livePositionDayPnl — removed by §1 (poll-only Day P&L redesign)'
  ).toBe(false);
});

test('SSOT: _lastCandidatesDayPnl stale-cache variable is present in derivatives page source', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8');

  // Declaration must be a plain let with JSDoc type (not $state, which would cause
  // state_unsafe_mutation inside $derived). Pattern: let _lastCandidatesDayPnl = /** @type ... */ (null);
  const hasPlainDecl = /let\s+_lastCandidatesDayPnl\s*=\s*\/\*\*\s*@type/.test(src);
  expect(
    hasPlainDecl,
    'derivatives page must declare _lastCandidatesDayPnl as a plain JSDoc-typed variable (not $state)'
  ).toBe(true);

  // Verify it is NOT $state (which would break the Svelte compiler rules)
  expect(
    src.includes('let _lastCandidatesDayPnl = $state('),
    'derivatives page must NOT declare _lastCandidatesDayPnl as $state inside $derived'
  ).toBe(false);
});

test('SSOT: candidatesDayPnl (via _enabledCandidateMetrics) uses _candDayPnl for per-row computation (not store lookups)', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8');

  // 2026-12 perf consolidation: candidatesDayPnl/candidatesDayPnlPct/
  // candidatesModelDayPnl/candidatesExpCostBasis each independently walked
  // candidatePositions calling _candDayPnl per row — up to 2 calls per leg
  // per tick just between the first two. The per-row call now happens
  // ONCE, inside the shared `_enabledCandidateMetrics` derived (passed as
  // the `dayPnlFor` accessor into `summarizeEnabledCandidates()` —
  // candidateMetricsSummary.js), and candidatesDayPnl itself reduces over
  // the already-computed `dayPnl` field via `sumEnabledDayPnl()`. The SSOT
  // guarantee this test protects (per-row _candDayPnl, never a store byKey
  // lookup that can miss a filtered-out symbol) is unchanged — only WHERE
  // _candDayPnl is called moved from 2+ sites to 1.
  const metricsBlockStart = src.indexOf('const _enabledCandidateMetrics = $derived.by(');
  expect(metricsBlockStart, '_enabledCandidateMetrics $derived.by block must exist').toBeGreaterThan(0);
  const metricsBlockEnd = src.indexOf('\n  });', metricsBlockStart) + 6;
  const metricsBlockBody = src.slice(metricsBlockStart, metricsBlockEnd);

  // Must pass _candDayPnl as the per-row accessor — the per-row SSOT that
  // reads each candidate's own qty+LTP (renamed from _dayPnlForLeg in an
  // earlier refactor).
  expect(
    metricsBlockBody.includes('dayPnlFor: _candDayPnl'),
    '_enabledCandidateMetrics must pass _candDayPnl as dayPnlFor — store lookups can return undefined for filtered symbols'
  ).toBe(true);

  // candidatesDayPnl itself must now aggregate via the shared reducer,
  // reading the already-computed array, rather than re-deriving per-row.
  const candBlockStart = src.indexOf('const candidatesDayPnl = $derived.by(');
  expect(candBlockStart, 'candidatesDayPnl $derived.by block must exist').toBeGreaterThan(0);
  const candBlockEnd = src.indexOf('\n  });', candBlockStart) + 6;
  const candBlockBody = src.slice(candBlockStart, candBlockEnd);
  expect(
    candBlockBody.includes('sumEnabledDayPnl('),
    'candidatesDayPnl must aggregate via sumEnabledDayPnl(_enabledCandidateMetrics, ...)'
  ).toBe(true);

  // Must NOT use store byKey lookups anywhere in either block — these can
  // miss symbols not present in _pulseByKey.
  for (const [label, block] of [['_enabledCandidateMetrics', metricsBlockBody], ['candidatesDayPnl', candBlockBody]]) {
    expect(
      block.includes('positionsDayPnlStore.byKey'),
      `${label} must NOT use positionsDayPnlStore.byKey (regresses CRUDEOIL/GOLDM to ₹0 when store is filtered)`
    ).toBe(false);
    expect(
      block.includes('holdingsDayPnlStore.byKey'),
      `${label} must NOT use holdingsDayPnlStore.byKey`
    ).toBe(false);
  }
});

test('SSOT: candidatesDayPnl returns stale cache when candidatePositions is empty', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8');

  const blockStart = src.indexOf('const candidatesDayPnl = $derived.by(');
  expect(blockStart, 'candidatesDayPnl $derived.by block must exist').toBeGreaterThan(0);
  const blockEnd = src.indexOf('\n  });', blockStart) + 6;
  const blockBody = src.slice(blockStart, blockEnd);

  // Must return stale value rather than null during transient empty candidatePositions
  expect(
    blockBody.includes('return _lastCandidatesDayPnl'),
    'candidatesDayPnl must return _lastCandidatesDayPnl as stale fallback when candidatePositions is empty'
  ).toBe(true);
});

test('SSOT: OptionsPayoff DAY P&L guard uses null-only check (shows 0 on flat days)', () => {
  const src = readOptionsPayoffSource(PAYOFF_SRC);

  // Guard must be `dayPnl != null` — not `dayPnl != null && dayPnl !== 0`
  // The `!== 0` clause incorrectly hid the DAY P&L row on flat days.
  expect(
    src.includes('{#if dayPnl != null && dayPnl !== 0}'),
    'OptionsPayoff must NOT have the old `dayPnl !== 0` guard — flat-day P&L row would be hidden'
  ).toBe(false);

  expect(
    src.includes('{#if dayPnl != null}'),
    'OptionsPayoff must use `{#if dayPnl != null}` — render DAY P&L row whenever store provides a value (including 0)'
  ).toBe(true);
});

test('SSOT: pulseUnified.js calls baseDayPnlForPosition (not livePositionDayPnl, not inline recompute)', () => {
  const src = fs.readFileSync(PULSE_SRC, 'utf8');
  expect(
    src.includes('baseDayPnlForPosition('),
    'pulseUnified.js must call baseDayPnlForPosition from nav.js'
  ).toBe(true);
  expect(
    /\blivePositionDayPnl\b/.test(src),
    'pulseUnified.js must NOT reference livePositionDayPnl — removed by §1'
  ).toBe(false);
});

test('Stale: no inline Day P&L formula computation left in consumers', () => {
  const derivSrc = fs.readFileSync(DERIV_SRC, 'utf8');
  const pulseSrc = fs.readFileSync(PULSE_SRC, 'utf8');

  // OLD pattern: inline computation of day P&L per row (e.g. "realisedToday" variable).
  // NEW pattern: both surfaces delegate to the single poll-only helper
  // (baseDayPnlForPosition) instead of reimplementing the atomic
  // baseline-diff formula or layering a live-tick delta on top of it.

  // Consumers must NOT inline the formula — they should call the nav.js helper.
  expect(
    derivSrc.includes('realisedToday'),
    'derivatives page must not inline realisedToday — delegate to baseDayPnlForPosition'
  ).toBe(false);
  expect(
    pulseSrc.includes('realisedToday'),
    'pulseUnified.js must not inline realisedToday — delegate to baseDayPnlForPosition'
  ).toBe(false);

  // nav.js MUST export the SSOT helper (baseDayPnlForPosition) — livePositionDayPnl
  // no longer exists (§1 removed it entirely).
  const navSrc = fs.readFileSync(NAV_SRC, 'utf8');
  expect(
    navSrc.includes('export function baseDayPnlForPosition('),
    'nav.js must export baseDayPnlForPosition (the atomic baseline-diff SSOT)'
  ).toBe(true);
  expect(
    navSrc.includes('export function currentTotalProfit('),
    'nav.js must export currentTotalProfit (the realised+unrealised aggregate SSOT)'
  ).toBe(true);
});

test('Stale: derivatives _candDayPnl delegates to baseDayPnlForPosition, no live-tick (untrack/getSnapshot) path', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8');

  // _candDayPnl is a short const arrow function delegating straight to
  // baseDayPnlForPosition (its body spans the parenthesised expression
  // over 2 lines — an eq-row `_storeDayPnl` ternary falling back to
  // baseDayPnlForPosition(c) — not a single line) — §1 removed the
  // live-tick rescue entirely, so there's no getSnapshot read left to
  // throttle-guard with untrack(). Captures through the closing `);` of
  // the arrow function body, not just its first line, so this test
  // doesn't silently pass/fail based on incidental line-wrapping.
  const fnStart = src.indexOf('const _candDayPnl = (');
  expect(fnStart, '_candDayPnl const declaration must exist').toBeGreaterThan(-1);

  const fnEnd = src.indexOf('\n  );', fnStart) + 5;
  const fnBody = src.slice(fnStart, fnEnd);
  expect(
    fnBody.includes('baseDayPnlForPosition('),
    `_candDayPnl must delegate to baseDayPnlForPosition. Got: "${fnBody.trim()}"`
  ).toBe(true);
  expect(
    fnBody.includes('untrack(') || fnBody.includes('getSnapshot('),
    '_candDayPnl must NOT read a live symbol snapshot — it is poll-only per §1'
  ).toBe(false);
});

// ── Live UI checks ────────────────────────────────────────────────────────────

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'mobile',  width: 390,  height: 844 },
];

for (const vp of VIEWPORTS) {
  test.describe(`Pulse ↔ Derivatives Day P&L parity [${vp.name}]`, () => {
    test.setTimeout(120_000);

    /**
     * Core parity test: load /admin/derivatives and /pulse in sequence,
     * collect Day P&L values per symbol, and assert that no underlying shows
     * a non-zero value on Pulse but zero on Derivatives for the same symbol.
     *
     * This is the exact CRUDEOIL/MCX failure mode reported 2026-07-04.
     */
    test(`Derivatives Snapshot Day P&L is non-zero where Pulse Positions shows non-zero [${vp.name}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });

      const pageErrors = [];
      page.on('pageerror', (err) => pageErrors.push(err.message));

      await armBook(page);

      // ── Step 1: collect Pulse Positions grid Day P&L per symbol ─────────────
      const xhrPulse = [];
      page.on('request', req => {
        if (['fetch', 'xhr'].includes(req.resourceType())) xhrPulse.push(req.url());
      });

      await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
      // Wait for ag-Grid rows to appear
      await page.locator('.ag-row').first().waitFor({ state: 'attached', timeout: 25_000 }).catch(() => {});

      // ── Perf budget (Pulse cold-load) ────────────────────────────────────────
      const apiReqsPulse = xhrPulse.filter(u => u.includes('/api/'));
      expect(
        apiReqsPulse.length,
        `Pulse cold-load XHR budget: ${apiReqsPulse.length} /api/ requests`
      ).toBeLessThan(60);

      // Collect { symbol, dayPnlText } from Pulse Positions rows.
      // ag-Grid row cells: the "Symbol" col has class .ag-col-sym, Day P&L uses
      // the colId 'day_pnl'. We read by column class since exact col IDs may vary.
      // Use evaluate for efficiency over N cells.
      const pulseRows = await page.evaluate(() => {
        const rows = document.querySelectorAll('.ag-row[row-index]');
        const out = [];
        for (const row of rows) {
          const symCell = row.querySelector('[col-id="tradingsymbol"]') ||
                          row.querySelector('.ag-col-sym');
          const dayCell = row.querySelector('[col-id="day_pnl"]');
          if (!symCell || !dayCell) continue;
          const sym = (symCell.textContent || '').trim().toUpperCase();
          const day = (dayCell.textContent || '').trim();
          if (sym) out.push({ sym, day });
        }
        return out;
      }).catch(() => []);

      // Filter to F&O rows (FUT / CE / PE suffix) — only these can have the stale-LTP issue
      const foPulseRows = pulseRows.filter(r =>
        /FUT$|CE$|PE$/i.test(r.sym)
      );

      if (foPulseRows.length === 0) {
        // No F&O positions in Pulse — nothing to compare
        const realErrors = pageErrors.filter(
          e => !e.includes('401') && !e.includes('405') && !e.includes('EventSource')
        );
        expect(realErrors).toHaveLength(0);
        return;
      }

      // ── Step 2: collect Derivatives Snapshot Day P&L per underlying ──────────
      await page.goto(`${BASE}/admin/derivatives`, {
        waitUntil: 'domcontentloaded',
        timeout: 30_000,
      });
      await page.locator('.opt-byund-card').waitFor({ state: 'attached', timeout: 25_000 });

      // Give the 4Hz _throttledTick one cycle to resolve
      await page.waitForTimeout(500);

      const derivRows = await page.evaluate(() => {
        const rows = document.querySelectorAll('.byund-row:not(.byund-row-total)');
        const out = [];
        for (const row of rows) {
          const undCell = row.querySelector('.byund-und');
          // Day P&L is the 4th .num span (0-indexed: ltp, pct, prevclose, DAY, ...)
          const numCells = row.querySelectorAll('.num');
          const dayCell = numCells[3]; // Day P&L column (index 3 after Spot/Day%/Prev Close)
          if (!undCell || !dayCell) continue;
          const und = (undCell.textContent || '').trim().toUpperCase();
          const day = (dayCell.textContent || '').trim();
          if (und) out.push({ und, day });
        }
        return out;
      }).catch(() => []);

      // ── Parity check ─────────────────────────────────────────────────────────
      const isZero = (t) => !t || t === '0' || t === '₹0' || t === '0.00' || t === '₹0.00';
      const isDash = (t) => t === '—' || t === '-';

      const violations = [];
      for (const pulseRow of foPulseRows) {
        if (isZero(pulseRow.day) || isDash(pulseRow.day)) continue; // skip flat/missing
        // Extract the underlying root from the symbol (strip expiry/strike/opttype)
        const rootMatch = pulseRow.sym.match(/^([A-Z]+)/);
        if (!rootMatch) continue;
        const root = rootMatch[1];

        // Find matching derivatives underlying row
        const derivRow = derivRows.find(d => d.und === root || pulseRow.sym.startsWith(d.und));
        if (!derivRow) continue; // symbol not in derivatives snapshot (may be NSE equity — OK)

        if (isZero(derivRow.day) && !isDash(derivRow.day)) {
          violations.push(
            `SYMBOL=${pulseRow.sym} ROOT=${root}: Pulse Day P&L="${pulseRow.day}" but Derivatives shows "${derivRow.day}" — stale-LTP rescue SSOT violation`
          );
        }
      }

      expect(
        violations,
        `Day P&L SSOT violations found:\n${violations.join('\n')}`
      ).toHaveLength(0);

      // No JS errors
      const realErrors = pageErrors.filter(
        e => !e.includes('401') && !e.includes('405') && !e.includes('EventSource')
      );
      expect(realErrors, 'No unexpected JS errors').toHaveLength(0);
    });

    test(`CRUDEOIL (if present): Derivatives Snapshot Day P&L is non-zero [${vp.name}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });

      const pageErrors = [];
      page.on('pageerror', err => pageErrors.push(err.message));

      await armBook(page);

      await page.goto(`${BASE}/admin/derivatives`, {
        waitUntil: 'domcontentloaded',
        timeout: 30_000,
      });
      await page.locator('.opt-byund-card').waitFor({ state: 'attached', timeout: 25_000 });
      await page.waitForTimeout(500);

      // Find CRUDEOIL row in Snapshot
      const crudeoilRow = page.locator('.byund-row:not(.byund-row-total)').filter({
        has: page.locator('.byund-und', { hasText: 'CRUDEOIL' }),
      });
      await expect(crudeoilRow.first()).toBeVisible({ timeout: 20_000 });

      // The Day P&L cell is the 4th .num inside the CRUDEOIL row
      const dayCell = crudeoilRow.first().locator('.num').nth(3);
      const dayText = ((await dayCell.textContent().catch(() => '')) || '').trim();

      const isZero = (t) => !t || t === '0' || t === '₹0' || t === '0.00' || t === '₹0.00';
      const isDash = (t) => t === '—' || t === '-';

      // If it's a dash, the market may be closed or the position is newly opened —
      // those are not failure states. Only fail on hard zero.
      if (!isDash(dayText)) {
        expect(
          isZero(dayText),
          `CRUDEOIL Snapshot Day P&L is "${dayText}" — expected non-zero (stale-LTP rescue should apply)`
        ).toBe(false);
      }

      const realErrors = pageErrors.filter(
        e => !e.includes('401') && !e.includes('405') && !e.includes('EventSource')
      );
      expect(realErrors, 'No unexpected JS errors').toHaveLength(0);
    });
  });
}
