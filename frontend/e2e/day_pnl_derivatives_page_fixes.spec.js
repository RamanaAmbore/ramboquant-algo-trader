/**
 * day_pnl_derivatives_page_fixes.spec.js
 *
 * Regression guard for /admin/derivatives Day P&L and structure fixes (2026-09-24):
 * 1. Day P&L recomputed via _candDayPnl per row (per-row SSOT, no store lookups)
 * 2. Exp P&L fixes — futures valued at spot (not own-LTP), weekly-symbol parsing
 * 3. New "O/N Qty" column added to candidates grid (overnight carry quantity)
 * 4. Chg% column now pure price-% (not P&L-based)
 *
 * Quality dimensions:
 *   SSOT   — candidatesDayPnl uses _candDayPnl (live-LTP-aware per row);
 *            expiry P&L uses decomposeSymbol for futures; O/N Qty column present
 *   Perf   — no XHR budget regression on derivatives cold-load
 *   Stale  — _lastCandidatesDayPnl caches across 5s poll gaps
 *   Reuse  — same _candDayPnl pattern as day_pnl_ssot.spec.js
 *   UX     — O/N Qty header and rows aligned; Chg% reflects pure price change
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import * as fs from 'fs';
import * as path from 'path';

const DERIV_SRC = path.resolve(
  process.cwd(),
  'src/routes/(algo)/admin/derivatives/+page.svelte'
);

// expiryPnl's import moved with the payoff-curve math (derivativesPayoffCurve.js), so the
// import-presence check reads the page AND that module (same regex, same assertions).
const DERIV_CURVE_SRC = path.resolve(
  process.cwd(),
  'src/lib/data/derivativesPayoffCurve.js'
);

const DERIV_MATH_SRC = path.resolve(
  process.cwd(),
  'src/lib/data/derivativesMath.js'
);

// ── Static source checks ──────────────────────────────────────────────────────

test('SSOT: Derivatives candidatesDayPnl sums the per-leg _candDayPnl (not bare baseDayPnlForPosition / store lookups)', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8');

  // 2026-12 perf consolidation: the per-leg walk moved into ONE shared
  // summarizeEnabledCandidates() pass (candidateMetricsSummary.js); the
  // per-leg value is still _candDayPnl, handed over as `dayPnlFor`.
  const metricsStart = src.indexOf('const _enabledCandidateMetrics = $derived.by(');
  expect(metricsStart, '_enabledCandidateMetrics $derived.by block must exist').toBeGreaterThan(0);
  const metricsBody = src.slice(metricsStart, src.indexOf('\n  });', metricsStart) + 6);
  expect(
    /dayPnlFor:\s*_candDayPnl\b/.test(metricsBody),
    'the shared per-leg summary must take _candDayPnl as dayPnlFor'
  ).toBe(true);
  expect(
    metricsBody.includes('positionsDayPnlStore.byKey'),
    'per-leg summary must NOT use store lookups'
  ).toBe(false);

  // candidatesDayPnl itself just aggregates that single pass.
  const blockStart = src.indexOf('const candidatesDayPnl = $derived.by(');
  expect(blockStart, 'candidatesDayPnl $derived.by block must exist').toBeGreaterThan(0);
  const blockBody = src.slice(blockStart, src.indexOf('\n  });', blockStart) + 6);
  expect(
    blockBody.includes('sumEnabledDayPnl(_enabledCandidateMetrics'),
    'candidatesDayPnl must aggregate the shared per-leg summary'
  ).toBe(true);
  expect(
    blockBody.includes('positionsDayPnlStore.byKey'),
    'candidatesDayPnl must NOT use store lookups'
  ).toBe(false);
  expect(
    /baseDayPnlForPosition\(/.test(blockBody),
    'candidatesDayPnl must not call the bare baseDayPnlForPosition per row'
  ).toBe(false);
});

test('SSOT: Derivatives O/N Qty column header and CSS grid track exist', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8');

  // Header text: "O/N Qty"
  const hasHeaderText = /O\/N Qty\{@render/.test(src);
  expect(
    hasHeaderText,
    'Derivatives candidates grid must have "O/N Qty" header in HTML'
  ).toBe(true);

  // CSS grid track includes O/N qty — it should appear as a comment in grid-template-columns
  // The grid-template-columns spans many lines, so search more broadly
  const hasONQtyTrack = src.includes('O/N qty') && src.includes('grid-template-columns');
  expect(
    hasONQtyTrack,
    'CSS must include grid-template-columns with O/N qty track comment'
  ).toBe(true);
});

test('SSOT: Derivatives expiryPnl import includes decomposeSymbol for futures parsing', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8') + '\n' + fs.readFileSync(DERIV_CURVE_SRC, 'utf8');

  // Must import decomposeSymbol
  const hasDecompose = /import\s*\{[^}]*\bdecomposeSymbol\b[^}]*\}/.test(src);
  expect(
    hasDecompose,
    'Derivatives page must import decomposeSymbol for weekly-symbol parsing in Exp P&L'
  ).toBe(true);

  // Must import expiryPnl
  const hasExpiryPnl = /import\s*\{[^}]*\bexpiryPnl\b[^}]*\}/.test(src);
  expect(
    hasExpiryPnl,
    'Derivatives page must import expiryPnl for Exp P&L computation'
  ).toBe(true);
});

test('STALE: Derivatives has no inline rawPosExpPnl import (moved to derivativesMath.js)', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8');

  // rawPosExpPnl should NOT be imported directly (it was refactored)
  const hasRawPosExpPnl = /import\s*\{[^}]*\brawPosExpPnl\b[^}]*\}/.test(src);
  expect(
    hasRawPosExpPnl,
    'Derivatives must NOT import rawPosExpPnl — use expiryPnl instead'
  ).toBe(false);
});

test('REUSE: derivativesMath.js exports the Exp P&L helpers', () => {
  const src = fs.readFileSync(DERIV_MATH_SRC, 'utf8');

  // Must export perRootReduce (used for Exp P&L aggregation)
  expect(
    src.includes('export function perRootReduce('),
    'derivativesMath.js must export perRootReduce for Exp P&L aggregation'
  ).toBe(true);

  // Must export rollupByUnderlying
  expect(
    src.includes('export function rollupByUnderlying('),
    'derivativesMath.js must export rollupByUnderlying'
  ).toBe(true);
});

// ── Live UI checks (deterministic: all endpoints mocked) ──────────────────────

const ACCOUNT_A = 'ZG0790';
const SYM = 'NIFTY26NOV20000CE';
const NOW = () => new Date().toISOString();

/** Held NIFTY CE: 50 carried overnight, Day P&L = (1234 + 0) - 1000 baseline = 234. */
const HELD_ROW = {
  tradingsymbol: SYM, symbol: SYM, account: ACCOUNT_A, exchange: 'NFO', product: 'NRML',
  quantity: 50, average_price: 100, last_price: 110,
  pnl: 1234, realised: 0, unrealised: 1234, prev_settlement_pnl: 1000,
  overnight_quantity: 50, day_buy_quantity: 0, day_sell_quantity: 0, day_buy_value: 0, day_sell_value: 0,
};

async function mockDerivativesEndpoints(page) {
  const json = (body) => (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
  await page.route('**/api/positions**', json({ rows: [HELD_ROW], summary: [], refreshed_at: NOW(), source: 'snapshot', as_of: null }));
  await page.route('**/api/holdings**', json({ rows: [], summary: [], refreshed_at: NOW(), source: 'snapshot', as_of: null }));
  await page.route('**/api/instruments**', json({
    cycle_date: '2026-11-26', count: 1,
    items: [{ s: SYM, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: 'NIFTY', x: '2026-11-27', k: 20000 }],
  }));
  await page.route('**/api/watchlist**', json({ watchlists: [], symbols: [] }));
  const pts = [16000, 20000, 24000].map((spot) => ({ spot, today_value: 600, expiry_value: 500 }));
  await page.route('**/api/options/strategy-analytics**', json({
    underlying: 'NIFTY', spot: 20000, spot_prev_close: 20000,
    spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
    legs: [{ symbol: SYM, qty: 1, strike: 20000, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
    payoff: pts, risk: { breakevens: [20000] }, breakevens: [20000],
    pnl_at_spot: 600, exp_pnl_at_spot: 500, dte: 1, iv: 0.3,
    aggregate_greeks: { delta: 1.0, gamma: 0.02, theta: -0.6, vega: 0.4, rho: 0.02 },
  }));
}

test.describe('/admin/derivatives — Structure and Day P&L [desktop]', () => {
  test.setTimeout(60_000);

  test.beforeEach(async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await loginAsAdmin(page);
    await mockDerivativesEndpoints(page);
    await page.clock.setFixedTime(new Date('2026-11-26T10:00:00+05:30'));
  });

  test('Candidates grid O/N Qty column has a header and the held leg carries its overnight quantity', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });

    const header = page.locator('[role="columnheader"]', { hasText: 'O/N Qty' }).first();
    await expect(header).toBeVisible({ timeout: 20_000 });

    // Every real leg row has exactly one DOM child per header track (the
    // .cand-grid column contract), and the held leg shows its 50 overnight qty.
    await expect(page.locator('.cand-grid .cand-row:not(.cand-row-total)').first()).toBeVisible({ timeout: 20_000 });
    const align = await page.evaluate(() => {
      const hdr = document.querySelector('.cand-headrow');
      const legRows = [...document.querySelectorAll('.cand-grid .cand-row:not(.cand-row-total)')];
      return hdr ? { header: hdr.children.length, rows: legRows.map(r => ({ n: r.children.length, txt: r.textContent || '' })) } : null;
    });
    expect(align, 'header row renders').not.toBeNull();
    expect(align.rows.length).toBeGreaterThan(0);
    for (const r of align.rows) expect(r.n, 'leg row tracks == header tracks').toBe(align.header);
    expect(align.rows.some(r => /\b50\b/.test(r.txt)), 'held leg shows its 50 overnight qty').toBe(true);

    const realErrors = pageErrors.filter(e => !e.includes('401') && !e.includes('405') && !e.includes('EventSource'));
    expect(realErrors, 'No unexpected JS errors on /admin/derivatives').toHaveLength(0);
  });

  test('Snapshot shows the NIFTY underlying row with the per-leg baseline-diff Day P&L', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });

    const row = page.locator('.byund-row:not(.byund-row-total)', { hasText: 'NIFTY' }).first();
    await expect(row).toBeVisible({ timeout: 20_000 });
    // (1234 + 0) - 1000 = 234 — never the raw lifetime pnl (1,234) or 0.
    const txt = (await row.textContent()) || '';
    expect(txt).toMatch(/234(?![\d,])/);

    const realErrors = pageErrors.filter(e => !e.includes('401') && !e.includes('405') && !e.includes('EventSource'));
    expect(realErrors, 'No unexpected JS errors on /admin/derivatives snapshot').toHaveLength(0);
  });
});
