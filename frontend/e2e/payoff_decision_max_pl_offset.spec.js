/**
 * payoff_decision_max_pl_offset.spec.js (issue #53)
 *
 * The Payoff chart plots the expiry curve shifted by the realised /
 * frozen-leg offset (partial close, closed leg). The Max P&L row, the
 * Capture levels and POP must shift with it, so Max P&L equals the plotted
 * curve's expiry peak (backend peak + realised offset). All APIs mocked;
 * desktop + mobile-portrait. Harness copied from payoff_decision_overlays.spec.js.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const ACCOUNT_A = 'ZG0790';
const QTY = 50;
const AVG_COST = 100;
const LTP = 116;
const PREV_CLOSE = 100;
const REALISED = 600;
const UNREALISED = 400;
const PREV_SETTLEMENT_PNL = 200;
const EXPECTED_DAY_PNL = REALISED + UNREALISED - PREV_SETTLEMENT_PNL; // 800
const EXP_PNL = 2345;
const TODAY_PNL = 1500;
const MODEL_DAY = 77;
const RISK = { breakevens: [19600, 20400], max_profit: 8000, max_loss: -3000, pop: 0.62, ev: 450 };
// Short-strangle-like expiry curve: +8000 plateau between the strikes, losses outside.
const DECISION_CURVE = (spot, expPnl, todayPnl) =>
  [-0.2, -0.1, -0.03, -0.02, 0, 0.02, 0.03, 0.1, 0.2].map((k, i) => ({
    spot: spot * (1 + k),
    today_value: todayPnl,
    expiry_value: Math.abs(k) <= 0.02 ? 8000 : Math.max(-3000, 8000 - (Math.abs(k) - 0.02) * 400000),
  }));

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

/** A position row carrying enough real fields that `dayPnl`/`dayPnlPct`
 *  resolve to the EXPECTED_* constants above via the app's own
 *  baseDayPnlForPosition / dayChangePct formulas — not a placeholder. */
function dayPnlOptionRow({ symbol, account, qty, avgCost, ltp, modelDayPnl = undefined }) {
  return {
    ...(modelDayPnl !== undefined ? { model_day_pnl: modelDayPnl } : {}),
    tradingsymbol: symbol, symbol, account,
    quantity: qty, average_price: avgCost, last_price: ltp,
    prev_close: PREV_CLOSE,
    pnl: REALISED + UNREALISED, realised: REALISED, unrealised: UNREALISED,
    prev_settlement_pnl: PREV_SETTLEMENT_PNL,
    overnight_quantity: qty, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };
}

async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

/**
 * @param {import('@playwright/test').Page} page
 * @param {{positionsRows: any[], instrumentItems: any[], strategyResponse: any}} opts
 */
async function mockCommonEndpoints(page, { positionsRows, instrumentItems, strategyResponse }) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody(positionsRows)) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-11-28', count: instrumentItems.length, items: instrumentItems }),
    });
  });
  await page.route('**/api/holdings**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
    });
  });
  await page.route('**/api/watchlist**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
  });
  await page.route('**/api/options/strategy-analytics**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(strategyResponse) });
  });
}

function flatCurve(expiryValue, todayValue, spotCenter) {
  const pts = [spotCenter * 0.8, spotCenter, spotCenter * 1.2];
  return pts.map((spot) => ({ spot, today_value: todayValue, expiry_value: expiryValue }));
}

async function gotoNiftyStrategy(page, { expPnl, todayPnl, spot = 20000, modelDayPnl = undefined, realised = REALISED }) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  // Pin the browser clock to the day BEFORE the mocked expiry below
  // (2026-11-27) — matches the fixture's own `dte: 1`. Without this, a
  // real "now" that has drifted past the mocked expiry (as it eventually
  // always will) makes the frontend's own expiry-freeze filter exclude
  // this leg before the mocked /api/options/strategy-analytics response
  // is ever consumed, leaving the client-side stub curve active
  // (LEGS stays "0" forever, every LIVE test in this file times out
  // waiting for it). `setFixedTime` only freezes Date.now()/new Date() —
  // all real timers/polling keep running normally, unlike clock.install's
  // default paused mode.
  await page.clock.setFixedTime(new Date('2026-11-26T10:00:00+05:30'));

  const SYM = 'NIFTY26NOV20000CE';
  await mockCommonEndpoints(page, {
    positionsRows: [{ ...dayPnlOptionRow({ symbol: SYM, account: ACCOUNT_A, qty: QTY, avgCost: AVG_COST, ltp: LTP, modelDayPnl }), realised }],
    instrumentItems: [
      { s: SYM, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: 'NIFTY', x: '2026-11-27', k: spot },
    ],
    strategyResponse: {
      underlying: 'NIFTY', spot, spot_prev_close: spot,
      // Synthetic anchor — same determinism knob the sibling spec uses —
      // guarantees `payoffSpot` resolves to `spot` regardless of any
      // real/live underlying quote tick, so the spot/Exp/Day pills'
      // shared `spot >= sMin && spot <= sMax` guard isn't accidentally
      // suppressed by a live tick landing outside the mocked curve.
      spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
      legs: [
        { symbol: SYM, qty: QTY, strike: spot, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } },
      ],
      payoff: DECISION_CURVE(spot, expPnl, todayPnl),
      risk: RISK, breakevens: RISK.breakevens, iv_proxy: 0.3, days_to_expiry: 30,
      pnl_at_spot: todayPnl, exp_pnl_at_spot: expPnl,
      dte: 1, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.02, theta: -0.6, vega: 0.4, rho: 0.02 },
    },
  });

  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  const overlay = page.locator('.payoff-stats');
  await expect(overlay).toBeVisible({ timeout: 20_000 });
  const legsChip = overlay;
  await expect(legsChip).not.toHaveAttribute('data-leg-count', '0', { timeout: 15_000 });
  return overlay;
}




const parseMoney = (t) => {
  const m = (t || '').replace(/,/g, '').match(/([\d.]+)\s*([KkLl]|Cr)?/);
  if (!m) return NaN;
  const mult = { k: 1e3, l: 1e5, cr: 1e7 }[(m[2] || '').toLowerCase()] || 1;
  return parseFloat(m[1]) * mult;
};

const OFFSET = 4000;

test.describe('Payoff Max P&L follows the expiry offset (#53)', () => {
  test('a negative Max P&L is red, the same --c-short token as every other negative P&L', async ({ page }) => {
    const tokenColor = (name) => page.evaluate((n) => {
      const el = document.createElement('span'); el.style.color = `var(${n})`; document.body.appendChild(el);
      const c = getComputedStyle(el).color; el.remove(); return c;
    }, name);
    const overlay = await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: TODAY_PNL, realised: -20000 });
    const row = overlay.locator('[data-testid="ps-row-maxpl"] .ps-v');
    await expect(row).toHaveCount(1, { timeout: 15_000 });
    expect(parseMoney(await row.textContent())).toBeGreaterThan(0);  // magnitude; the sign is shown by the text and colour
    await expect(row).toContainText('−');
    await expect(row).toHaveClass(/ps-neg/);
    expect(await row.evaluate((el) => getComputedStyle(el).color)).toBe(await tokenColor('--c-short'));
  });


  test('Max P&L row = backend expiry peak + realised offset (partly closed leg), Capture follows', async ({ page }) => {
    const overlay = await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: TODAY_PNL, realised: OFFSET });
    const row = overlay.locator('[data-testid="ps-row-maxpl"] .ps-v');
    await expect(row).toHaveCount(1, { timeout: 15_000 });
    // Backend peak 8000 + realised 4000 = 12K (unshifted would read 8K).
    expect(parseMoney(await row.textContent())).toBeCloseTo(8000 + OFFSET, -2);
    await expect(row).toHaveClass(/ps-pos/);  // positive Max P&L is green
    // Risk & EV card shares the same shifted decision: EV of the plotted curve (~2K at the
    // live spot and 1.23 days) + 4000 realised (unshifted would read ~2K).
    const evCell = page.locator('.kv-pair', { has: page.locator('.kv-k', { hasText: /^EV/ }) }).locator('.kv-v').first();
    await expect(evCell).toBeVisible({ timeout: 10_000 });
    const cardEv = parseMoney(await evCell.textContent());
    expect(cardEv).toBeGreaterThan(5500);
    expect(cardEv).toBeLessThan(6500);
    // Breakevens on the card are the zero crossings of the SHIFTED curve: the mocked curve never
    // drops below -3000, so +4000 realised leaves none (unshifted backend list: 19,600 / 20,400).
    const beCell = page.locator('.kv-pair', { has: page.locator('.kv-k', { hasText: /^Breakevens/ }) }).locator('.kv-v').first();
    await expect(beCell).toBeVisible({ timeout: 10_000 });
    await expect(beCell).not.toContainText('19,600');
    await expect(beCell).not.toContainText('20,400');
    await page.locator('[data-testid="pd-chip-capture"]').click();
    const lab = page.locator('[data-testid="pd-cap-label-50"]');
    await expect(lab).toHaveCount(1);
    // 50% of 12000 = 6K (unshifted: 4K).
    const cap = parseMoney(((await lab.textContent()) || '').replace(/^\s*\d+%/, ''));
    expect(cap).toBeGreaterThan(5500);
    expect(cap).toBeLessThan(6500);
  });
});
