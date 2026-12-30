/**
 * day_pnl_performance_page_valueGetter.spec.js
 *
 * Regression guard for PerformancePage Day P&L column (2026-09-24):
 * The `day_change_val` column now uses a valueGetter that applies
 * the selector Day P&L (bookRows.js, #187) per row (TOTAL passes through
 * its own precomputed value). Individual rows must sum to the pinned
 * TOTAL row shown in the same grid.
 *
 * Quality dimensions:
 *   SSOT   — rows carry bookRows' baseDayPnlForPosition result;
 *            TOTAL row detected via _isTotal || tradingsymbol === 'TOTAL'
 *   Perf   — ag-Grid valueGetter lightweight (no API calls)
 *   Stale  — TOTAL row aggregation matches sum of per-row baseline diffs
 *   Reuse  — same selector as derivatives/dashboard
 *   UX     — position rows sum to TOTAL directly above/below them
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import * as fs from 'fs';
import * as path from 'path';


const PERF_SRC = path.resolve(
  process.cwd(),
  'src/lib/PerformancePage.svelte'
);

// ── Static source checks ──────────────────────────────────────────────────────

test('SSOT: PerformancePage rows carry the selector Day P&L (baseDayPnlForPosition via bookRows)', () => {
  const src = fs.readFileSync(PERF_SRC, 'utf8');
  const book = fs.readFileSync(path.resolve(process.cwd(), 'src/lib/data/bookRows.js'), 'utf8');

  // #187: the page no longer applies the formula itself; it maps the store's
  // selected rows, and bookRows.js is the one place the formula is applied.
  expect(
    /import\s*\{[^}]*\bgridPositionRow\b[^}]*\}\s*from\s*'\$lib\/data\/bookRows\.js'/.test(src),
    'PerformancePage.svelte must import gridPositionRow from bookRows'
  ).toBe(true);
  expect(src).toContain('portfolioStore.positions.rows.map(gridPositionRow)');
  expect(book, 'selectPosition applies the SSOT formula to the raw row').toContain('const day = baseDayPnlForPosition(r);');
  expect(book).toContain('_day_pnl: day,');
  expect(book, 'the grid row shows the selected figure').toContain('day_change_val: r._day_pnl,');
});

test('SSOT: PerformancePage day_change_val column has valueGetter calling baseDayPnlForPosition', () => {
  const src = fs.readFileSync(PERF_SRC, 'utf8');

  // Find the day_change_val column definition
  const colStart = src.indexOf("{ colId: 'day_change_val'");
  expect(colStart, 'day_change_val column definition must exist').toBeGreaterThan(0);

  const colEnd = src.indexOf('},', colStart) + 2;
  const colBody = src.slice(colStart, colEnd);

  // Must have valueGetter
  expect(
    colBody.includes('valueGetter:'),
    'day_change_val column must have a valueGetter'
  ).toBe(true);

  // Regular rows show the selected figure; no second computation here.
  expect(
    colBody.includes('return isBaselineGap(d) ? null : d?.day_change_val;'),
    'valueGetter must show the selector Day P&L for regular rows'
  ).toBe(true);

  // A baseline-gap row renders "—" (null), never the lifetime-P&L substitute
  // (2026-11 Day P&L audit; MarketPulse's Day P&L column follows the same rule).
  expect(
    colBody.includes('isBaselineGap('),
    'valueGetter must return null for baseline-gap rows via isBaselineGap'
  ).toBe(true);

  // Must detect TOTAL row via _isTotal or tradingsymbol === 'TOTAL'
  const hasTotalDetect = colBody.includes('_isTotal') || colBody.includes("tradingsymbol === 'TOTAL'");
  expect(
    hasTotalDetect,
    'valueGetter must detect TOTAL row via _isTotal or tradingsymbol === "TOTAL"'
  ).toBe(true);

  // TOTAL row must pass through its precomputed value
  expect(
    /(p\.data|d)\.day_change_val/.test(colBody),
    'TOTAL row must pass through its own precomputed day_change_val'
  ).toBe(true);
});

// ── Live UI checks (deterministic: positions/holdings/funds mocked) ───────────

const NOW = () => new Date().toISOString();

/** Position whose Day P&L (baseline-diff) is exactly `dayPnl`. */
function mkPos(sym, dayPnl) {
  const base = 10000;
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'NFO', product: 'NRML', account: 'ZG0790',
    quantity: 50, average_price: 100, last_price: 110,
    pnl: base + dayPnl, realised: 0, unrealised: base + dayPnl, prev_settlement_pnl: base,
    overnight_quantity: 50, day_buy_quantity: 0, day_sell_quantity: 0, day_buy_value: 0, day_sell_value: 0,
  };
}

/** "₹12K" / "-₹5K" / "₹1.5L" / "₹800" -> number. */
function parseCompact(t) {
  const m = String(t).replace(/,/g, '').match(/(-?)\s*₹?\s*(-?)([\d.]+)\s*(K|L|Cr|C)?/i);
  if (!m) return NaN;
  const mult = { K: 1e3, L: 1e5, CR: 1e7, C: 1e7 }[(m[4] || '').toUpperCase()] || 1;
  return (m[1] || m[2] ? -1 : 1) * parseFloat(m[3]) * mult;
}

test.describe('/performance — Positions Day P&L column sums to TOTAL [desktop]', () => {
  test.setTimeout(60_000);

  test('Individual position rows sum to the TOTAL row', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));

    await loginAsAdmin(page);
    const json = (body) => (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    const rows = [mkPos('NIFTY26DECFUT', 12000), mkPos('BANKNIFTY26DECFUT', 8000), mkPos('FINNIFTY26DECFUT', -5000)];
    await page.route('**/api/positions**', json({ rows, summary: [], refreshed_at: NOW(), source: 'live', as_of: null }));
    await page.route('**/api/holdings**', json({ rows: [], summary: [], refreshed_at: NOW(), source: 'live', as_of: null }));
    await page.route('**/api/funds**', json({ rows: [], refreshed_at: NOW(), stale_accounts: [] }));

    await page.goto('/performance', { waitUntil: 'domcontentloaded', timeout: 30_000 });

    // The position rows' Market P&L cells (col-id day_change_val) — the TOTAL
    // row is a pinned-bottom row carrying its own precomputed total.
    const cells = page.locator('.ag-row[row-id] [col-id="day_change_val"]');
    await expect.poll(async () => await cells.count(), { timeout: 25_000 }).toBeGreaterThanOrEqual(4);

    const data = await page.evaluate(() => {
      const out = [];
      for (const rowEl of document.querySelectorAll('.ag-row[row-id]')) {
        const cell = rowEl.querySelector('[col-id="day_change_val"]');
        if (!cell) continue;
        const id = rowEl.getAttribute('row-id') || '';
        const pinned = rowEl.classList.contains('ag-row-pinned-bottom') || rowEl.closest('.ag-floating-bottom') != null;
        out.push({ id, pinned, text: (cell.textContent || '').trim() });
      }
      return out;
    });
    const real = data.filter(r => !r.pinned && !/TOTAL/i.test(r.id) && /FUT/.test(r.id));
    const total = data.find(r => r.pinned || /TOTAL/i.test(r.id));
    expect(real.length, 'three mocked position rows render').toBe(3);
    expect(total, 'a TOTAL row renders').toBeTruthy();

    const sum = real.reduce((s, r) => s + parseCompact(r.text), 0);
    // 12000 + 8000 - 5000 = 15000
    expect(sum).toBeCloseTo(15000, -2);
    expect(parseCompact(total.text)).toBeCloseTo(sum, -2);

    const realErrors = pageErrors.filter(e => !e.includes('401') && !e.includes('405') && !e.includes('EventSource'));
    expect(realErrors, 'No unexpected JS errors').toHaveLength(0);
  });
});
