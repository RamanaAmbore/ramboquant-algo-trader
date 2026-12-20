/**
 * legs_grid_qty_color_scoping.spec.js
 *
 * Regression guard for a Svelte scoped-CSS bug: `.kv-pos`/`.kv-neg`
 * (Qty column long/short color) and `.cell-muted` (O/N Qty column) were
 * only ever defined in the PARENT (+page.svelte)'s <style> block, for
 * its OWN direct markup — Svelte's scoped CSS is per-component, so a
 * rule defined in the parent never reaches elements rendered inside a
 * CHILD component's own template (CandidateLegRow.svelte here). Both
 * classes rendered with no color at all in the derivatives Legs grid.
 *
 * Fix: define `.kv-pos`/`.kv-neg`/`.cell-muted` in
 * CandidateLegRow.svelte's own <style> block too (same color tokens).
 *
 * Mocked (no live F&O positions needed): /api/positions serves one long
 * and one short NFO option row, so the Qty cells always render kv-pos /
 * kv-neg and the O/N Qty cell always renders .cell-muted.
 *
 * Five quality dimensions:
 *  1. SSOT   — computed colour of the Qty cells equals the palette tokens
 *              (long #4ade80, short #f87171), read from the rendered DOM.
 *  2. Perf   — one page load, no polling.
 *  3. Stale  — CandidateLegRow.svelte declares its own kv-pos/kv-neg/cell-muted rules.
 *  4. Reuse  — mocks follow derivatives_legs_account_column_pin.spec.js.
 *  5. UX     — Qty and O/N Qty cells differ from the row's default text colour.
 */
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const __dirname = dirname(fileURLToPath(import.meta.url));
const LEG_ROW_SOURCE_PATH = join(
  __dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', 'CandidateLegRow.svelte'
);

const UNDERLYING = 'NIFTY';
const ACCOUNT = 'ZG0790';
const FUTURE_EXPIRY = '2026-12-31';
const LONG_SYM = 'NIFTY26DEC23000CE';
const SHORT_SYM = 'NIFTY26DEC23200PE';

function _row(sym, qty, strike, type) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'NFO',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account: ACCOUNT, source: 'live', strike, instrument_type: type,
  };
}

async function _mockEndpoints(page, rows) {
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/positions**', (route) => route.fulfill(json({
    rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null,
  })));
  await page.route('**/api/instruments**', (route) => route.fulfill(json({
    cycle_date: '2026-09-29', count: 2,
    items: [
      { s: LONG_SYM, e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k: 23000 },
      { s: SHORT_SYM, e: 'NFO', t: 'PE', ls: 75, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k: 23200 },
    ],
  })));
  await page.route('**/api/holdings**', (route) => route.fulfill(json({
    rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null,
  })));
  await page.route('**/api/watchlist**', (route) => route.fulfill(json({ watchlists: [], symbols: [] })));
  await page.route('**/api/simulator/status**', (route) => route.fulfill(json({ active: false })));
  await page.route('**/api/options/strategy-analytics**', (route) => {
    const body = route.request().postDataJSON();
    const _greeks = { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 };
    route.fulfill(json({
      underlying: UNDERLYING, spot: 23000, spot_prev_close: 22900,
      legs: (body?.legs ?? []).map((l) => ({ ...l, greeks: _greeks })),
      payoff: [
        { spot: 20000, today_value: -500, expiry_value: -500 },
        { spot: 23000, today_value: 750, expiry_value: 750 },
        { spot: 26000, today_value: 2000, expiry_value: 2000 },
      ],
      risk: { breakevens: [22000] }, breakevens: [22000],
      pnl_at_spot: 750, exp_pnl_at_spot: 750,
      dte: 180, iv: 0.18, aggregate_greeks: _greeks,
    }));
  });
  await page.route('**/api/quotes/stream', (route) => route.fulfill({
    status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n',
  }));
}

test('Legs grid Qty and O/N Qty cells are colored, not the muted/default text color', async ({ page }) => {
  await loginAsAdmin(page);
  await _mockEndpoints(page, [
    _row(LONG_SYM, 75, 23000, 'CE'),
    _row(SHORT_SYM, -75, 23200, 'PE'),
  ]);
  await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await expect(page.locator('#opt-legs-view')).toBeVisible({ timeout: 20_000 });

  const legRows = page.locator('.cand-row:not(.cand-row-total)');
  await expect(legRows).toHaveCount(2, { timeout: 20_000 });

  // Long row: Qty cell is kv-pos → palette long green.
  // The grid renders the contract as NIFTY-31DEC26-23000-CE, not the raw tradingsymbol.
  const longRow = legRows.filter({ hasText: /23000-CE/ });
  const longQty = longRow.locator('.kv-pos').first();
  await expect(longQty).toBeVisible();
  expect(await longQty.evaluate((el) => getComputedStyle(el).color)).toBe('rgb(74, 222, 128)');

  // Short row: Qty cell is kv-neg → palette short red.
  const shortRow = legRows.filter({ hasText: /23200-PE/ });
  const shortQty = shortRow.locator('.kv-neg').first();
  await expect(shortQty).toBeVisible();
  expect(await shortQty.evaluate((el) => getComputedStyle(el).color)).toBe('rgb(248, 113, 113)');

  // O/N Qty column: .cell-muted, always rendered, must be dimmed (not default).
  const defaultSlate = await longRow.first().evaluate((el) => getComputedStyle(el).color);
  const onQty = longRow.locator('.cell-muted').first();
  await expect(onQty).toBeVisible();
  const onQtyColor = await onQty.evaluate((el) => getComputedStyle(el).color);
  expect(
    onQtyColor,
    `O/N Qty cell colour (${onQtyColor}) must differ from the row's default text colour (${defaultSlate})`,
  ).not.toBe(defaultSlate);
});

test('stale: CandidateLegRow.svelte declares its own kv-pos / kv-neg / cell-muted colour rules', () => {
  const src = readFileSync(LEG_ROW_SOURCE_PATH, 'utf-8');
  expect(src).toMatch(/\.kv-pos\s*\{\s*color:\s*var\(--c-long\)/);
  expect(src).toMatch(/\.kv-neg\s*\{\s*color:\s*var\(--c-short\)/);
  expect(src).toMatch(/\.cell-muted\s*\{\s*color:\s*var\(--algo-slate-muted\)/);
});
