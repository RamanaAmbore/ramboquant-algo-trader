/**
 * payoff_pill_popups.spec.js (2026-12-20)
 *
 * The Payoff chart's two bottom-of-spot-line pills (Day P&L and
 * "Market / Model / Exp P&L") open a labelled InfoHint popup on click /
 * Enter / Space. The popup values are the pill's own text segments
 * (single-sourced). The top-left stat overlay no longer carries the
 * duplicated Day P&L / Day Mdl P&L / Mark / Model / Exp rows while the
 * pills are visible; when the spot is panned out of the view window (but
 * still inside the curve data range) a compact combined fallback row
 * keeps the figures on screen.
 *
 * Runs on chromium-desktop and mobile-portrait. Every API is mocked
 * (same harness as payoff_chart_day_pnl_gold_pill.spec.js); no networkidle.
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

async function gotoNiftyStrategy(page, { expPnl, todayPnl, spot = 20000, modelDayPnl = undefined }) {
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
    positionsRows: [dayPnlOptionRow({ symbol: SYM, account: ACCOUNT_A, qty: QTY, avgCost: AVG_COST, ltp: LTP, modelDayPnl })],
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
      payoff: flatCurve(expPnl, todayPnl, spot),
      risk: { breakevens: [spot] }, breakevens: [spot],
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


const digits = (t) => (t || '').replace(/[₹,\s+]/g, '');
const popupOf = (page, testid) =>
  page.locator('[role="tooltip"]').filter({ has: page.locator(`[data-testid="${testid}"]`) });

test.describe('Payoff pills — click popups + overlay de-duplication (2026-12-20)', () => {
  test('Exp pill opens a popup listing Market / Model / Exp P&L equal to the pill text segments; Escape closes', async ({ page }) => {
    await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: TODAY_PNL, modelDayPnl: MODEL_DAY });
    const pillText = page.locator('.payoff-exp-pill-text').first();
    await expect(pillText).toBeVisible({ timeout: 15_000 });
    const segs = ((await pillText.textContent()) || '').split('/').map((x) => x.trim());
    expect(segs).toHaveLength(3);

    const hit = page.locator('[data-testid="payoff-exp-pill-hit"]');
    await expect(hit).toHaveCount(1);
    await hit.click();
    const pop = popupOf(page, 'pp-exp');
    await expect(pop).toBeVisible({ timeout: 10_000 });
    await expect(pop.locator('[data-testid="pp-market"] .pp-k')).toHaveText('Market P&L');
    await expect(pop.locator('[data-testid="pp-model"] .pp-k')).toHaveText('Model P&L');
    await expect(pop.locator('[data-testid="pp-exp"] .pp-k')).toHaveText('Exp P&L');
    await expect(pop.locator('[data-testid="pp-market"] .pp-v')).toHaveText(segs[0]);
    await expect(pop.locator('[data-testid="pp-model"] .pp-v')).toHaveText(segs[1]);
    await expect(pop.locator('[data-testid="pp-exp"] .pp-v')).toHaveText(segs[2]);
    // Exp includes the chart's realised/ADJ offset, so assert a real figure, not the raw mock value.
    expect(Number.isFinite(parseFloat(digits(segs[2])))).toBe(true);
    // One-line meaning under each value.
    await expect(pop.locator('.pp-m')).toHaveCount(3);

    await page.keyboard.press('Escape');
    await expect(pop).toHaveCount(0);
  });

  test('Day pill opens a popup with Market Day P&L and Day Model P&L equal to the pill segments', async ({ page }) => {
    await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: TODAY_PNL, modelDayPnl: MODEL_DAY });
    const pillText = page.locator('.payoff-day-pnl-pill-text').first();
    await expect(pillText).toBeVisible({ timeout: 15_000 });
    const segs = ((await pillText.textContent()) || '').split('/').map((x) => x.trim());
    expect(segs).toHaveLength(2);

    await page.locator('[data-testid="payoff-day-pill-hit"]').click();
    const pop = popupOf(page, 'pp-day-market');
    await expect(pop).toBeVisible({ timeout: 10_000 });
    await expect(pop.locator('[data-testid="pp-day-market"] .pp-k')).toHaveText('Market Day P&L');
    await expect(pop.locator('[data-testid="pp-day-model"] .pp-k')).toHaveText('Day Model P&L');
    await expect(pop.locator('[data-testid="pp-day-market"] .pp-v')).toHaveText(segs[0]);
    await expect(pop.locator('[data-testid="pp-day-model"] .pp-v')).toHaveText(segs[1]);
    expect(digits(segs[0])).toContain(String(EXPECTED_DAY_PNL));

    // Outside click closes it like every other InfoHint.
    await page.mouse.click(5, 5);
    await expect(pop).toHaveCount(0);
  });

  test('pill hit targets are keyboard operable (Enter / Space) with a >=44px tall hit area and unchanged pill visuals', async ({ page }) => {
    await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: TODAY_PNL });
    const exp = page.locator('[data-testid="payoff-exp-pill-hit"]');
    const day = page.locator('[data-testid="payoff-day-pill-hit"]');
    await expect(exp).toBeVisible({ timeout: 15_000 });
    await expect(day).toBeVisible();
    for (const [loc, key] of [[exp, 'Enter'], [day, ' ']]) {
      const h = await loc.evaluate((el) => {
        const b = el.getBoundingClientRect().height;
        const after = parseFloat(getComputedStyle(el, '::after').height) || 0;
        return { b, after };
      });
      // Own 26px box + the outward-extending ::after reaches 44px total.
      expect(Math.max(h.b, h.after), 'hit area height').toBeGreaterThanOrEqual(44);
      expect((await loc.boundingBox()).width).toBeGreaterThanOrEqual(44);
      expect(await loc.getAttribute('aria-label')).toMatch(/P&L/);
      await loc.focus();
      await page.keyboard.press(key);
      await expect(loc).toHaveAttribute('aria-expanded', 'true');
      await page.keyboard.press('Escape');
      await expect(loc).toHaveAttribute('aria-expanded', 'false');
    }
    // Pill visuals still present (unchanged construction).
    await expect(page.locator('.payoff-exp-pill')).toHaveCount(1);
    await expect(page.locator('.payoff-day-pnl-pill')).toHaveCount(1);
  });

  test('stat overlay no longer duplicates the pill figures but keeps LTP / Legs', async ({ page }) => {
    const overlay = await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: TODAY_PNL, modelDayPnl: MODEL_DAY });
    await expect(page.locator('.payoff-exp-pill')).toBeVisible({ timeout: 15_000 });
    for (const label of ['Day P&L', 'Day Mdl P&L', 'Mark P&L', 'Model P&L', 'Exp P&L']) {
      await expect(overlay.locator('.ps-k', { hasText: label }), `${label} row must be gone`).toHaveCount(0);
    }
    await expect(overlay.locator('.ps-k', { hasText: 'LTP' }).first()).toBeVisible();
    // Legs / Close rows were removed (2026-12-20): count rides on data-leg-count, close in the Chg % hint.
    await expect(overlay.locator('.ps-k', { hasText: 'Legs' })).toHaveCount(0);
    await expect(overlay.locator('.ps-k', { hasText: 'Close' })).toHaveCount(0);
    await expect(overlay).toHaveAttribute('data-leg-count', /^[1-9]/);
  });

  test('panning the spot out of view hides the pills and brings back the labelled stat rows with the same figures', async ({ page }) => {
    const overlay = await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: TODAY_PNL, modelDayPnl: MODEL_DAY });
    const pillText = page.locator('.payoff-exp-pill-text').first();
    await expect(pillText).toBeVisible({ timeout: 15_000 });
    const pillSegs = ((await pillText.textContent()) || '').split('/').map((x) => digits(x));
    const daySegs = ((await page.locator('.payoff-day-pnl-pill-text').first().textContent()) || '').split('/').map((x) => digits(x));

    const svg = page.locator('svg.payoff-svg').first();
    const box = await svg.boundingBox();
    if (!box) throw new Error('payoff svg bounding box not found');
    const clientX = box.x + (650 / 720) * box.width;
    const clientY = box.y + box.height / 2;
    for (let i = 0; i < 20; i++) {
      await svg.dispatchEvent('wheel', { deltaY: -500, clientX, clientY });
    }
    await expect(page.getByRole('button', { name: 'Reset zoom' })).toBeVisible({ timeout: 5_000 });

    await expect(page.locator('[data-testid="payoff-exp-pill-hit"]')).toHaveCount(0);
    await expect(page.locator('[data-testid="payoff-day-pill-hit"]')).toHaveCount(0);
    const rowVal = async (label) => {
      const r = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: label }) });
      await expect(r, `${label} row`).toHaveCount(1);
      return digits(await r.locator('.ps-v').textContent());
    };
    expect(await rowVal('Mark P&L')).toBe(pillSegs[0]);
    expect(await rowVal('Exp P&L')).toBe(pillSegs[2]);
    // Model P&L row only exists when the chart offset is non-zero; when present it equals the pill's Model segment.
    const modelRow = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: /^Model P&L/ }) });
    if (await modelRow.count()) expect(digits(await modelRow.locator('.ps-v').textContent())).toBe(pillSegs[1]);
    expect(await rowVal('Day P&L')).toBe(daySegs[0]);
    expect(await rowVal('Day Mdl P&L')).toBe(daySegs[1]);

    // Spot back in view: rows disappear again, pills return.
    await page.getByRole('button', { name: 'Reset zoom' }).click();
    await expect(page.locator('[data-testid="payoff-exp-pill-hit"]')).toHaveCount(1);
    await expect(overlay.locator('.ps-k', { hasText: 'Exp P&L' })).toHaveCount(0);
  });
});
