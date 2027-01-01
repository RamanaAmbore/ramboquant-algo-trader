/**
 * Closed (qty 0) position rows on the rendered MarketPulse Positions grid
 * (2026-12-16 closed-row audit). Mocked /api/positions only; each case
 * renders ONE closed row and compares every displayed cell to the
 * hand-computed value (see __tests__/data/closedRowValues.test.js for the
 * derivations). No networkidle; own port via PLAYWRIGHT_BASE_URL.
 *
 *   PLAYWRIGHT_SKIP_WEBSERVER=1 PLAYWRIGHT_BASE_URL=http://localhost:5192 \
 *   npx playwright test e2e/closed_position_row_values.spec.js \
 *     --project=chromium-desktop --project=mobile-portrait --workers=1
 */
import { FUTURE_EXPIRY } from './fixtures/futureExpiry.js';
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockInstrumentMasterB } from './fixtures/groupB_env.js';

const TIMEOUT = 30_000;
const MARKET_OPEN = { nse_open: true, mcx_open: true, any_open: true, is_holiday: false };

function num(text) {
  const t = String(text || '').replace(/[₹$,%\s*]/g, '');
  if (!t || t === '—') return null;
  const m = t.match(/^([+\-−]?)([\d.]+)([KLC]?)$/);
  if (!m) return NaN;
  const mult = { '': 1, K: 1e3, L: 1e5, C: 1e7 }[m[3]];
  return (m[1] === '-' || m[1] === '−' ? -1 : 1) * Number(m[2]) * mult;
}

const base = { account: 'ZG0790', exchange: 'MCX', product: 'NRML', realised: 0, day_change_val: 0,
  day_change_percentage: 0, pnl_percentage: 0, underlying_ltp: null };

// expected = { col-id: [value, absTolerance] | null (blank/—) }
const CASES = [
  ['overnight short closed', {
    ...base, tradingsymbol: 'GOLD26DEC126000PE', quantity: 0, average_price: 0, last_price: 1950, prev_close: 2000,
    overnight_quantity: -300, day_buy_quantity: 300, day_buy_value: 570000, day_sell_quantity: 0, day_sell_value: 0,
    pnl: 90000, unrealised: 90000, prev_settlement_pnl: 60000, lots: 3 },
  { qty_net: [300, 0.5], lots: [3, 0.05], avg_combined: [2200, 0.5], day_pnl: [30000, 600], pnl: [90000, 1500],
    pnl_pct: [13.64, 0.1], day_pnl_pct: [5, 0.1], overnight_qty: [-300, 0.5], exp_pnl: [90000, 1500] }],
  ['overnight long closed', {
    ...base, tradingsymbol: 'GOLD26DEC127000CE', quantity: 0, average_price: 0, last_price: 2310, prev_close: 2250,
    overnight_quantity: 200, day_buy_quantity: 0, day_buy_value: 0, day_sell_quantity: 200, day_sell_value: 460000,
    pnl: 40000, unrealised: 40000, prev_settlement_pnl: 30000, lots: 2 },
  { qty_net: [200, 0.5], lots: [2, 0.05], avg_combined: [2100, 0.5], day_pnl: [10000, 300], pnl: [40000, 800],
    pnl_pct: [9.52, 0.1], day_pnl_pct: [2.22, 0.1], overnight_qty: [200, 0.5] }],
  ['same-day full close (direction unknown: Avg blank, never a guess)', {
    ...base, tradingsymbol: 'GOLD26DEC125000PE', quantity: 0, average_price: 0, last_price: 2150, prev_close: 0,
    overnight_quantity: 0, day_buy_quantity: 300, day_buy_value: 600000, day_sell_quantity: 300, day_sell_value: 630000,
    pnl: 30000, unrealised: 30000, prev_settlement_pnl: null, lots: 3 },
  { qty_net: [300, 0.5], lots: [3, 0.05], avg_combined: null, day_pnl: [30000, 600], pnl: [30000, 600],
    pnl_pct: null, overnight_qty: null }],
  ['partial close (open remainder)', {
    ...base, tradingsymbol: 'GOLD26DEC128000PE', quantity: -200, average_price: 2200, last_price: 1950, prev_close: 2000,
    overnight_quantity: -300, day_buy_quantity: 100, day_buy_value: 190000, day_sell_quantity: 0, day_sell_value: 0,
    pnl: 80000, unrealised: 80000, prev_settlement_pnl: 60000, lots: null },
  { qty_net: [-200, 0.5], avg_combined: [2200, 0.5], day_pnl: [20000, 400], pnl: [80000, 1500], overnight_qty: [-300, 0.5] }],
];

async function install(page, rows) {
  // Instrument master: the MCX GOLD contracts in the closed rows, so lot size
  // resolves (qty_net / lots are derived from it) instead of an empty envelope.
  await mockInstrumentMasterB(page, ['GOLD26DEC126000PE', 'GOLD26DEC127000CE', 'GOLD26DEC125000PE', 'GOLD26DEC128000PE'].map((s) => ({
    s, e: 'MCX', t: s.endsWith('CE') ? 'CE' : 'PE', ls: 100, ts: 1, u: 'GOLD', x: FUTURE_EXPIRY, k: Number(s.match(/(\d+)(CE|PE)$/)[1]),
  })));
  await page.route(/\/api\/market\/status\/?(\?.*)?$/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(MARKET_OPEN) }));
  await page.route(/\/api\/quote\/batch\/?(\?.*)?$/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ refreshed_at: new Date().toISOString(), as_of: new Date().toISOString(), items: [] }) }));
  await page.route(/\/api\/positions\/?(\?.*)?$/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows, summary: [], refreshed_at: new Date().toISOString(), stale_accounts: [] }) }));
  for (const p of ['holdings', 'funds']) {
    await page.route(new RegExp(`\\/api\\/${p}\\/?(\\?.*)?$`), (r) =>
      r.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), stale_accounts: [] }) }));
  }
}

test.describe('closed position rows on the Pulse Positions grid', () => {
  test.setTimeout(90_000);
  for (const [name, row, expected] of CASES) {
    test(name, async ({ page }) => {
      await loginAsAdmin(page);
      await install(page, [row]);
      const polled = page.waitForResponse(/\/api\/positions\/?(\?.*)?$/, { timeout: TIMEOUT });
      await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
      await polled;
      const grid = page.locator('.mp-bucket-positions .bucket-grid').first();
      await expect(grid).toBeVisible({ timeout: TIMEOUT });
      // The grid also renders an underlying header row (`row-und`, "GOLD U")
      // whose row-index is 0 for closed legs and 1 for the orphan (open)
      // leg, so the leg is found by class, not row-index: the one centre-
      // section row that is not the underlying header.
      const legRow = grid.locator('.ag-center-cols-container .ag-row:not(.row-und)');
      await expect(legRow).toHaveCount(1, { timeout: TIMEOUT });
      const cell = async (colId) => {
        const loc = legRow.locator(`[col-id="${colId}"]`).first();
        for (let i = 0; i < 30 && !(await loc.count()); i += 1) {
          await grid.locator('.ag-body-horizontal-scroll-viewport').first()
            .evaluate((el, n) => { el.scrollLeft = n * 250; }, i);
          await loc.waitFor({ state: 'attached', timeout: 1_000 }).catch(() => {});
        }
        await expect(loc).toBeVisible({ timeout: TIMEOUT });
        return num(await loc.textContent());
      };
      for (const [colId, want] of Object.entries(expected)) {
        const got = await cell(colId);
        if (want == null) { expect(got, `${colId} must be blank`).toBeNull(); continue; }
        expect(got, `${colId} rendered blank`).not.toBeNull();
        expect(Math.abs(got - want[0]), `${colId}: got ${got}, want ${want[0]}`).toBeLessThanOrEqual(want[1]);
      }
    });
  }
});
