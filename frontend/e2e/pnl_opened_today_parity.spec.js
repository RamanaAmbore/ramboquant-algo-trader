/**
 * Opened-today parity + lifecycle matrix on the rendered app (2026-12-16
 * operator follow-up). Mocked /api/positions only; own port via
 * PLAYWRIGHT_BASE_URL; no networkidle.
 *
 *  1. A position opened TODAY (no overnight qty, no baseline): P&L (lifetime)
 *     and Day (Market) P&L are IDENTICAL — NavStrip slot 1 vs slot 3 and the
 *     Pulse Positions row's Market P&L vs P&L cells, even when a live quote
 *     moves the LTP away from the polled price (Pulse used to recompute the
 *     lifetime figure from the live tick while Day P&L stayed poll-only).
 *  2. Carried positions across partial close / full close / close+reopen /
 *     flip: NavStrip Market P&L == the FIFO hand value (baseline-diff).
 *
 * Run:
 *   PLAYWRIGHT_SKIP_WEBSERVER=1 PLAYWRIGHT_BASE_URL=http://localhost:5191 \
 *   npx playwright test e2e/pnl_opened_today_parity.spec.js \
 *     --project=chromium-desktop --project=mobile-portrait --workers=1
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 20_000;
const MARKET_OPEN = { nse_open: true, mcx_open: true, any_open: true, is_holiday: false };

function parseMoney(text) {
  const t = String(text || '').replace(/[₹$,\s*]/g, '');
  if (!t || t === '—') return null;
  const m = t.match(/^([+\-−]?)([\d.]+)([KLC]?)$/);
  if (!m) return NaN;
  const mult = { '': 1, K: 1e3, L: 1e5, C: 1e7 }[m[3]];
  return (m[1] === '-' || m[1] === '−' ? -1 : 1) * Number(m[2]) * mult;
}

const base = { account: 'ZG0790', exchange: 'MCX', product: 'NRML', pnl_percentage: 0,
  day_change_val: 0, day_change_percentage: 0, realised: 0, underlying_ltp: 124333,
  underlying_anchor_contract: 'GOLD27FEBFUT' };

// Opened today: sold 150 @ 2500, ltp 2299 -> pnl = day = 150*201 = 30,150.
const NEW_LEG = { ...base, tradingsymbol: 'GOLDM26DEC124000CE', quantity: -150, average_price: 2500,
  last_price: 2299, prev_close: 3974.5, overnight_quantity: 0, day_sell_quantity: 150, day_sell_value: 375000,
  prev_settlement_pnl: null, pnl: 30150, unrealised: 30150 };

// Carried lifecycles, A0=100 PC=110 LTP=120 (hand values from the FIFO ledger).
//  partial close  oq+1000, sell 400@125: day = 400*15 + 600*10 = 12,000
//  full close     oq+1000, sell 1000@125: day = 15,000
//  close+reopen   oq+1000, sell 1000@125, buy 600@118: day = 15,000 + 600*2 = 16,200
//  flip           oq+1000, sell 1500@125: day = 1000*15 + 500*(125-120) = 17,500
const carried = (sym, qty, oq, bq, sq, bv, sv, day) => ({
  ...base, tradingsymbol: sym, quantity: qty, average_price: 100, last_price: 120, prev_close: 110,
  overnight_quantity: oq, day_buy_quantity: bq, day_sell_quantity: sq, day_buy_value: bv, day_sell_value: sv,
  prev_settlement_pnl: 10000, pnl: 10000 + day, unrealised: 10000 + day, underlying_ltp: null });
const CARRIED = [
  carried('GOLD26DEC130000PE', 600, 1000, 0, 400, 0, 400 * 125, 12000),
  carried('GOLD26DEC131000PE', 0, 1000, 0, 1000, 0, 1000 * 125, 15000),
  carried('GOLD26DEC132000PE', 600, 1000, 600, 1000, 600 * 118, 1000 * 125, 16200),
  carried('GOLD26DEC133000PE', -500, 1000, 0, 1500, 0, 1500 * 125, 17500),
];

async function install(page, rows, liveBump = 0) {
  await page.route(/\/api\/market\/status\/?(\?.*)?$/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(MARKET_OPEN) }));
  await page.route(/\/api\/quote\/batch\/?(\?.*)?$/, async (route) => {
    let keys = [];
    try { keys = route.request().postDataJSON()?.keys || []; } catch { /* none */ }
    const items = keys.map((k) => {
      const i = k.indexOf(':');
      const sym = i >= 0 ? k.slice(i + 1) : k;
      const row = rows.find((r) => r.tradingsymbol === sym);
      return { exchange: i >= 0 ? k.slice(0, i) : 'MCX', tradingsymbol: sym,
        ltp: row && liveBump ? row.last_price + liveBump : 0, close: 0, open: 0, change: 0, change_pct: 0, volume: 0, oi: 0 };
    });
    await route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ refreshed_at: new Date().toISOString(), as_of: new Date().toISOString(), items }) });
  });
  await page.route(/\/api\/positions\/?(\?.*)?$/, (r) =>
    r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows, summary: [], refreshed_at: new Date().toISOString(), stale_accounts: [] }) }));
  // Pulse resolves each position row against the instrument master and drops
  // unresolved rows, so the Positions grid stays empty without this mock.
  await page.route('**/api/instruments**', (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: '2026-12-17', count: 1, items: [
      { s: NEW_LEG.tradingsymbol, e: 'MCX', t: 'CE', ls: 10, ts: 1, u: 'GOLDM', x: '2026-12-31', k: 124000 },
    ] }) }));
  // Watchlist: MarketPulse expects an array of lists (see pulseEnv.js).
  await page.route('**/api/watchlist**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '[]' }));
  for (const p of ['holdings', 'funds']) {
    await page.route(new RegExp(`\\/api\\/${p}\\/?(\\?.*)?$`), (r) =>
      r.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), stale_accounts: [] }) }));
  }
}

const strip = (page) => page.locator('.ps-strip').first().locator('.ps-agg').first();
const slot = (page, n) => strip(page).locator('.ps-agg-v').nth(n);

async function open(page, rows, path, liveBump = 0) {
  await loginAsAdmin(page);
  await install(page, rows, liveBump);
  const polled = page.waitForResponse(/\/api\/positions\/?(\?.*)?$/, { timeout: TIMEOUT });
  await page.goto(path, { waitUntil: 'domcontentloaded' });
  await polled;
  await expect(slot(page, 0)).toBeVisible({ timeout: TIMEOUT });
  await expect(slot(page, 0)).not.toHaveText('—', { timeout: TIMEOUT });
  // The pill first paints 0 until the underlying spots / instruments land;
  // wait for the computed value instead of racing that first paint.
  await expect.poll(async () => parseMoney(await slot(page, 0).textContent()), { timeout: TIMEOUT }).not.toBe(0);
}

test.describe('opened today: lifetime P&L == Day P&L', () => {
  test.setTimeout(60_000);

  test('NavStrip: Market P&L (slot 1) and lifetime P&L (slot 3) show the identical value', async ({ page }) => {
    await open(page, [NEW_LEG], '/dashboard');
    const day = (await slot(page, 0).textContent())?.trim();
    const life = (await slot(page, 2).textContent())?.trim();
    expect(parseMoney(day)).toBeGreaterThan(30_000 - 400);
    expect(parseMoney(day)).toBeLessThan(30_150 + 400);
    expect(life).toBe(day);
  });

  test('Pulse Positions row: Market P&L cell == P&L cell, also after a live quote moves the LTP', async ({ page }) => {
    await open(page, [NEW_LEG], '/pulse', 40);
    const grid = page.locator('.mp-bucket-positions .bucket-grid').first();
    await expect(grid).toBeVisible({ timeout: TIMEOUT });
    // The NEW_LEG position row is identified by its own symbol cell (pinned
    // left container), then its row-index selects the centre-column cells.
    // row-index 0 is an empty placeholder row in the Positions bucket.
    const symCell = grid.locator('[col-id="tradingsymbol"]').filter({ hasText: 'GOLDM-31DEC26-124000-CE' }).first();
    await expect(symCell).toBeAttached({ timeout: TIMEOUT });
    const rowIdx = await symCell.evaluate((el) => el.closest('.ag-row')?.getAttribute('row-index'));
    const posRow = grid.locator(`.ag-center-cols-container .ag-row[row-index="${rowIdx}"]`);
    const cell = async (colId) => {
      // narrow viewports virtualise columns: scroll the grid viewport until the cell renders
      const loc = posRow.locator(`[col-id="${colId}"]`).first();
      for (let i = 0; i < 12 && !(await loc.count()); i += 1) {
        await grid.locator('.ag-body-horizontal-scroll-viewport').first().evaluate((el, n) => { el.scrollLeft = n * 300; }, i);
        await page.waitForTimeout(150);
      }
      await expect(loc).toBeVisible({ timeout: TIMEOUT });
      return (await loc.textContent())?.trim();
    };
    const day = await cell('day_pnl');
    const life = await cell('pnl');
    expect(day).toBeTruthy();
    expect(life, 'lifetime must equal Day P&L for a position opened today').toBe(day);
  });
});

test.describe('carried lifecycles: NavStrip Market P&L == FIFO hand value', () => {
  test.setTimeout(60_000);
  const CASES = [
    ['partial close', [CARRIED[0]], 12_000],
    ['full close', [CARRIED[1]], 15_000],
    ['close + reopen', [CARRIED[2]], 16_200],
    ['flip', [CARRIED[3]], 17_500],
    ['all four together', CARRIED, 12_000 + 15_000 + 16_200 + 17_500],
  ];
  for (const [name, rows, expected] of CASES) {
    test(name, async ({ page }) => {
      await open(page, rows, '/dashboard');
      const got = parseMoney(await slot(page, 0).textContent());
      const tol = 600;   // pills render compact: 5 digits -> nearest K
      expect(got).toBeGreaterThan(expected - tol);
      expect(got).toBeLessThan(expected + tol);
    });
  }
});
