/**
 * pulse_equity_ce_suffix_not_option.spec.js
 *
 * P1 SSOT fix — pulseUnified.parseSymbol() derived opt_type from a bare
 * /CE$/ even when the instruments cache said t='EQ', so a RELIANCE row on
 * Pulse was option-tinted (sym-ce) and its underlying joined the option
 * underlying set. The cache row now wins; the suffix fallback is
 * digit-anchored. Mocked APIs; own port via PLAYWRIGHT_BASE_URL.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 20_000;
const MARKET_OPEN = { nse_open: true, mcx_open: true, any_open: true, is_holiday: false };
const NOW = () => new Date().toISOString();

const RELIANCE = { account: 'ZG0790', exchange: 'NSE', product: 'CNC', tradingsymbol: 'RELIANCE',
  quantity: 10, average_price: 2900, last_price: 2950, prev_close: 2930, pnl: 500, unrealised: 500,
  pnl_percentage: 1.7, day_change_val: 200, day_change_percentage: 0.68, realised: 0, overnight_quantity: 10 };
const OPT = { account: 'ZG0790', exchange: 'NFO', product: 'NRML', tradingsymbol: 'NIFTY26DEC24000CE',
  quantity: 75, average_price: 100, last_price: 110, prev_close: 105, pnl: 750, unrealised: 750,
  pnl_percentage: 10, day_change_val: 375, day_change_percentage: 4.7, realised: 0, overnight_quantity: 75 };

test('Pulse: an equity ending in CE is never option-tinted', async ({ page }) => {
  test.setTimeout(60_000);
  await loginAsAdmin(page);
  await page.route(/\/api\/market\/status\/?(\?.*)?$/, (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(MARKET_OPEN) }));
  const exp = new Date(Date.now() + 25 * 86_400_000).toISOString().slice(0, 10);
  const items = [
    { s: 'RELIANCE', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05, u: 'RELIANCE', x: '', k: 0 },
    { s: 'NIFTY26DEC24000CE', e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: exp, k: 24000 },
    { s: 'RELIANCE26DEC2800CE', e: 'NFO', t: 'CE', ls: 250, ts: 0.05, u: 'RELIANCE', x: exp, k: 2800 },
  ];
  await page.route('**/api/instruments**', (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: NOW().slice(0, 10), count: items.length, items }) }));
  await page.route(/\/api\/positions\/?(\?.*)?$/, (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: [RELIANCE, OPT], summary: [], refreshed_at: NOW(), stale_accounts: [] }) }));
  for (const p of ['holdings', 'funds']) {
    await page.route(new RegExp(`\\/api\\/${p}\\/?(\\?.*)?$`), (r) => r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: NOW(), stale_accounts: [] }) }));
  }
  // Watchlist rows render in the LEFT grid, the only one that applies the CE/PE
  // symbol tint (the right/positions grid never does) — so this is where an
  // option-misclassified equity would actually show.
  // Rows must be BUILT against a warm instruments cache (as on a real page after the
  // first visit) — otherwise the cold-cache regex fallback hides the bug, and ag-Grid
  // never repaints the symbol cell when only opt_type changes later.
  const warmCache = () => page.evaluate(async () => {
    const m = await import('/src/lib/data/instruments.js');
    await m.loadInstruments();
  });
  const LIST = { id: 1, name: 'Default', is_default: true, is_pinned: true, is_global: false, item_count: 2 };
  await page.route(/\/api\/watchlist\/?(\?.*)?$/, (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify([LIST]) }));
  await page.route(/\/api\/watchlist\/1\/?(\?.*)?$/, async (r) => { await warmCache(); await r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ ...LIST, items: [
      { id: 11, tradingsymbol: 'RELIANCE', exchange: 'NSE', position: 0 },
      { id: 12, tradingsymbol: 'NIFTY26DEC24000CE', exchange: 'NFO', position: 1 },
    ] }) }); });
  await page.route(/\/api\/watchlist\/1\/quotes\/?(\?.*)?$/, (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ items: [] }) }));
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const grid = page.locator('.mp-bucket-positions .bucket-grid').first();
  await expect(grid).toBeVisible({ timeout: TIMEOUT });
  // Positive control: the real option IS option-tinted in the left (watchlist) grid.
  const left = page.locator('.mp-bucket-pinwatch').first();
  const optMain = left.locator('.sym-main.sym-ce').first();
  await expect(optMain).toBeVisible({ timeout: TIMEOUT });
  // The equity ending in CE must render as a plain symbol: no sym-ce / sym-pe anywhere on its row.
  const relMain = left.locator('.sym-main', { hasText: 'RELIANCE' }).first();
  await expect(relMain).toBeVisible({ timeout: TIMEOUT });
  await expect(relMain).not.toHaveClass(/sym-(ce|pe)/);
  await expect(left.locator('.ag-row').filter({ hasText: 'RELIANCE' }).locator('.sym-ce, .sym-pe')).toHaveCount(0);
});
