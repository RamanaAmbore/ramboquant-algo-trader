/**
 * Model P&L across position lifecycles (2026-12-16 audit) — real mounted
 * NavStrip / NavBreakdown / Pulse Positions grid with a mocked /api/positions.
 *
 * Operator: "closed positions' P&L is same as Model P&L; Day P&L and Day
 * Model P&L are same and frozen ... many issues in various P&L and Model P&L
 * calculations when positions are closed PARTIALLY, or closed and REOPENED."
 *
 * The backend now stamps `model_day_pnl` on every resolvable F&O row (open
 * option: actual + model correction; future: linear; flat leg: realised).
 * This spec feeds one book containing a PARTIAL close, a FULL close, a
 * CLOSE + REOPEN and a FLIP and asserts the rendered NavStrip Model pill is
 * the sum of those per-row values (not the Market P&L, not a fallback), that an
 * unresolved OPEN leg is marked with `*`, and that a closed leg with no value
 * is NOT silently substituted by its actual Day P&L.
 *
 * Mocked: /api/positions, /api/holdings, /api/funds, /api/market/status,
 * /api/quote/batch. No networkidle. Own port: PLAYWRIGHT_BASE_URL.
 *
 * Run:
 *   PLAYWRIGHT_SKIP_WEBSERVER=1 PLAYWRIGHT_BASE_URL=http://localhost:5191 \
 *   npx playwright test e2e/model_pnl_lifecycle.spec.js \
 *     --project=chromium-desktop --project=mobile-portrait --workers=1
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 20_000;
const MARKET_OPEN = { nse_open: true, mcx_open: true, any_open: true, is_holiday: false };

/** "₹5.48L" / "-₹1.2L" / "491K" / "—" (+ optional trailing *) -> number|null */
function parseMoney(text) {
  const t = String(text || '').replace(/[₹$,\s*]/g, '');
  if (!t || t === '—') return null;
  const m = t.match(/^([+\-−]?)([\d.]+)([KLC]?)$/);
  if (!m) return NaN;
  const mult = { '': 1, K: 1e3, L: 1e5, C: 1e7 }[m[3]];
  return (m[1] === '-' || m[1] === '−' ? -1 : 1) * Number(m[2]) * mult;
}

const base = {
  account: 'ZG0790', exchange: 'MCX', product: 'NRML', average_price: 0,
  pnl_percentage: 0, day_change_val: 0, day_change_percentage: 0, realised: 0,
  underlying_ltp: 124333, underlying_anchor_contract: 'GOLD27FEBFUT',
};

// PARTIAL close: oq -400, bought 100 back, q -300. Market day = 906700-199850 = 706,850.
const PARTIAL = { ...base, tradingsymbol: 'GOLD26DEC125000CE', quantity: -300, last_price: 2300, prev_close: 4158.5,
  overnight_quantity: -400, day_buy_quantity: 100, day_buy_value: 230000, day_sell_quantity: 0, day_sell_value: 0,
  prev_settlement_pnl: 199850, pnl: 906700, model_day_pnl: 650000, model_day_pnl_basis: 'model' };
// FULL close (flat): realised 36,980 is final, backend stamps it as the model value.
const CLOSED = { ...base, tradingsymbol: 'GOLDM26DEC124000CE', quantity: 0, last_price: 2299, prev_close: 3974.5,
  overnight_quantity: 0, day_buy_quantity: 150, day_sell_quantity: 150, prev_settlement_pnl: null,
  pnl: 36980, realised: 36980, model_day_pnl: 36980, model_day_pnl_basis: 'realised' };
// CLOSE + REOPEN same side: oq 100, sold 100, bought 40. Market day = 900-500 = 400.
const REOPEN = { ...base, tradingsymbol: 'GOLD26DEC130000PE', quantity: 40, last_price: 120, prev_close: 80,
  overnight_quantity: 100, day_sell_quantity: 100, day_buy_quantity: 40, prev_settlement_pnl: 500, pnl: 900,
  model_day_pnl: 520, model_day_pnl_basis: 'model' };
// FLIP long 100 -> short 100 (live ZJ GOLD27FEBFUT): Market day = -514800+318300 = -196,500.
const FLIP = { ...base, tradingsymbol: 'GOLD27FEBFUT', underlying_ltp: null, underlying_anchor_contract: null,
  quantity: -100, last_price: 124333, prev_close: 127300, overnight_quantity: 100, day_sell_quantity: 200,
  day_sell_value: 200 * 124000, prev_settlement_pnl: -318300, pnl: -514800,
  model_day_pnl: -196500, model_day_pnl_basis: 'linear' };
// OPEN leg the backend could not price (no model value). Market day = -30000-28340 = -58,340.
const UNRESOLVED = { ...base, tradingsymbol: 'GOLDM26DEC127000PE', quantity: -40, last_price: 4505, prev_close: 3046.5,
  overnight_quantity: -40, prev_settlement_pnl: 28340, pnl: -30000, model_day_pnl: null, model_day_pnl_basis: null };

async function installMocks(page, rows) {
  await page.route(/\/api\/market\/status\/?(\?.*)?$/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(MARKET_OPEN) }));
  await page.route(/\/api\/quote\/batch\/?(\?.*)?$/, async (route) => {
    let keys = [];
    try { keys = route.request().postDataJSON()?.keys || []; } catch { /* no body */ }
    const items = keys.map((k) => {
      const i = k.indexOf(':');
      return { exchange: i >= 0 ? k.slice(0, i) : 'MCX', tradingsymbol: i >= 0 ? k.slice(i + 1) : k,
        ltp: 0, close: 0, open: 0, change: 0, change_pct: 0, volume: 0, oi: 0 };
    });
    await route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ refreshed_at: new Date().toISOString(), as_of: new Date().toISOString(), items }) });
  });
  await page.route(/\/api\/positions\/?(\?.*)?$/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows, summary: [], refreshed_at: new Date().toISOString(), stale_accounts: [] }) }));
  for (const p of ['holdings', 'funds']) {
    await page.route(new RegExp(`\\/api\\/${p}\\/?(\\?.*)?$`), (r) =>
      r.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), stale_accounts: [] }) }));
  }
}

const strip = (page) => page.locator('.ps-strip').first().locator('.ps-agg').first();
const modelPill = (page) => strip(page).locator('.ps-model').first();
const marketPill = (page) => strip(page).locator('.ps-agg-v').first();

async function load(page, rows, { expectModel = true } = {}) {
  await loginAsAdmin(page);
  await installMocks(page, rows);
  const polled = page.waitForResponse(/\/api\/positions\/?(\?.*)?$/, { timeout: TIMEOUT });
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  await polled;
  await expect(modelPill(page)).toBeVisible({ timeout: TIMEOUT });
  // let the store ingest the poll; a pill that must stay '—' is then checked by the caller
  if (expectModel) {
    await expect(modelPill(page)).not.toHaveText('—', { timeout: TIMEOUT });
    // Market pill first paints 0 until the spot quotes land; wait for the computed value.
    await expect.poll(async () => parseMoney(await marketPill(page).textContent()), { timeout: TIMEOUT }).not.toBe(0);
    await expect.poll(async () => parseMoney(await modelPill(page).textContent()), { timeout: TIMEOUT }).not.toBe(0);
  }
  else await page.waitForTimeout(1_500);
}

test.describe('Model P&L across lifecycles (NavStrip P:2)', () => {
  test.setTimeout(60_000);

  test('partial + full close + reopen + flip: Model = sum of per-row model values, distinct from Market, no marker', async ({ page }) => {
    await load(page, [PARTIAL, CLOSED, REOPEN, FLIP]);
    const model = parseMoney(await modelPill(page).textContent());
    const market = parseMoney(await marketPill(page).textContent());
    // 650,000 + 36,980 + 520 - 196,500 = 491,000  (compact L format, 2 dp => +/-500)
    expect(model).toBeGreaterThan(490_000 - 600);
    expect(model).toBeLessThan(491_000 + 600);
    // Market = 706,850 + 36,980 + 400 - 196,500 = 547,730
    expect(market).toBeGreaterThan(547_730 - 600);
    expect(market).toBeLessThan(547_730 + 600);
    expect(Math.abs(model - market), 'Model must not equal Market for a book with repriced open legs').toBeGreaterThan(30_000);
    await expect(modelPill(page)).toHaveAttribute('data-model-gap', '0');
    expect(await modelPill(page).textContent()).not.toContain('*');
  });

  test('a flipped future keeps its sign: Model total is not inflated by the old qty x (ltp - prev_close) formula', async ({ page }) => {
    await load(page, [FLIP]);
    const model = parseMoney(await modelPill(page).textContent());
    expect(model).toBeLessThan(0);                 // old formula: +2.97L
    expect(model).toBeGreaterThan(-196_500 - 600);
    expect(model).toBeLessThan(-196_500 + 600);
    await expect(modelPill(page)).toHaveClass(/ps-neg/);
  });

  test('an OPEN leg with no model value is summed at its actual Day P&L but MARKED with * and a tooltip', async ({ page }) => {
    await load(page, [PARTIAL, CLOSED, REOPEN, FLIP, UNRESOLVED]);
    const txt = (await modelPill(page).textContent()) || '';
    expect(txt).toContain('*');
    // 491,000 + (-58,340) = 432,660
    const model = parseMoney(txt);
    expect(model).toBeGreaterThan(432_660 - 600);
    expect(model).toBeLessThan(432_660 + 600);
    await expect(modelPill(page)).toHaveAttribute('data-model-gap', '1');
    await expect(modelPill(page)).toHaveAttribute('title', /no model value yet/);
  });

  test('a CLOSED leg with no model value is NOT substituted by its actual Day P&L (Model != Market)', async ({ page }) => {
    await load(page, [{ ...CLOSED, model_day_pnl: null, model_day_pnl_basis: null }], { expectModel: false });
    // Market shows the realised day P&L; Model shows the empty placeholder.
    await expect(marketPill(page)).not.toHaveText('—', { timeout: TIMEOUT });
    await expect(modelPill(page)).toHaveText('—');
    await expect(modelPill(page)).toHaveAttribute('data-model-gap', '0');
  });

  test('pure-equity book: the Model pill counts the equity row at its actual Day P&L (2026-12-18, all positions)', async ({ page }) => {
    await load(page, [{ ...base, exchange: 'NSE', tradingsymbol: 'RELIANCE', quantity: 10, last_price: 100,
      prev_close: 99, pnl: 10, prev_settlement_pnl: 0, overnight_quantity: 10, model_day_pnl: null }]);
    await expect(modelPill(page)).not.toHaveText('—');
    await expect(modelPill(page)).toHaveAttribute('data-model-gap', '0');
  });
});

test.describe('NavBreakdown P popup shows the per-account Model P&L with the gap marker', () => {
  test.setTimeout(60_000);

  test('Model column total matches the pill and carries * when an open leg is unresolved', async ({ page }) => {
    await load(page, [PARTIAL, CLOSED, REOPEN, FLIP, UNRESOLVED]);
    await modelPill(page).click();
    const total = page.locator('.ag-floating-bottom [col-id="model"]').first();
    await expect(total).toBeVisible({ timeout: TIMEOUT });
    const txt = (await total.textContent()) || '';
    expect(txt).toContain('*');
    expect(parseMoney(txt)).toBeGreaterThan(432_660 - 600);
    expect(parseMoney(txt)).toBeLessThan(432_660 + 600);
  });
});
