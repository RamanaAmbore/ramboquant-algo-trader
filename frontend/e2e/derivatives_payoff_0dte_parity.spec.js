/**
 * derivatives_payoff_0dte_parity.spec.js
 *
 * DTE slider at 0: the Today curve must BE the Exp curve, including on a book
 * with a closed (realised) leg. Regression: what-if mode dropped the realised
 * offset from the Today curve only, leaving a constant vertical gap.
 *
 * Fully mocked. The closed leg carries REALISED so "both curves omit it" fails too.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { num } from './fixtures/payoffPills.js';

const ACCOUNT = 'ZG0790';
const FUT = 'NIFTY26DECFUT';
const CE = 'NIFTY26DEC25000CE';
const CLOSED = 'NIFTY26DEC25500CE';
const SPOT = 25000;
const DTE = 4.8;                 // live slider position
const REALISED = -319000;        // closed leg, locked in
const EXP_AT_SPOT = 290000;      // raw expiry curve at spot (no realised)
const TIME_VALUE = 5000;         // today premium per remaining day

const SPOTS = [20000, 22500, 24000, 24500, SPOT, 25500, 26000, 27500, 30000];
const expiryRaw = (s) => EXP_AT_SPOT - Math.abs(s - SPOT) * 40;
const curve = (asOf) => SPOTS.map((spot) => ({
  spot, expiry_value: expiryRaw(spot),
  today_value: expiryRaw(spot) + (asOf ?? DTE) * TIME_VALUE,
}));

const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
const list = (rows) => ({ rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null });
const row = (symbol, qty, extra = {}) => ({
  tradingsymbol: symbol, symbol, account: ACCOUNT, quantity: qty, average_price: 150, last_price: 170,
  pnl: 0, realised: 0, unrealised: 0, overnight_quantity: qty,
  day_buy_quantity: 0, day_sell_quantity: 0, day_buy_value: 0, day_sell_value: 0, ...extra,
});

async function mockAll(page) {
  await page.route('**/api/quotes/stream', (r) => r.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
  await page.route('**/api/positions**', (r) => r.fulfill(json(list([
    row(FUT, 25, { average_price: SPOT, last_price: SPOT }),
    row(CE, -25),
    row(CLOSED, 0, {
      pnl: REALISED, realised: REALISED, overnight_quantity: 0,
      day_buy_quantity: 25, day_sell_quantity: 25,
    }),
  ]))));
  const inst = (s, t, k) => ({ s, e: 'NFO', t, ls: 25, ts: 0.05, u: 'NIFTY', x: '2026-12-31', k });
  await page.route('**/api/instruments**', (r) => r.fulfill(json({
    cycle_date: '2026-10-23', count: 3,
    items: [inst(FUT, 'FUT', 0), inst(CE, 'CE', 25000), inst(CLOSED, 'CE', 25500)],
  })));
  await page.route('**/api/holdings**', (r) => r.fulfill(json(list([]))));
  await page.route('**/api/watchlist**', (r) => r.fulfill(json({ watchlists: [], symbols: [] })));
  await page.route('**/api/simulator/status**', (r) => r.fulfill(json({ active: false })));
  await page.route('**/api/options/strategy-analytics**', (r) => {
    const asOf = r.request().postDataJSON()?.as_of_days ?? null;
    const greeks = { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 };
    r.fulfill(json({
      underlying: 'NIFTY', spot: SPOT, spot_prev_close: SPOT,
      spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
      legs: [{ symbol: FUT, qty: 25 }, { symbol: CE, qty: -25, strike: 25000, opt_type: 'CE', greeks }],
      payoff: curve(asOf), risk: { breakevens: [] }, breakevens: [],
      days_to_expiry: DTE, iv: 0.2, aggregate_greeks: greeks,
    }));
  });
}

async function drag(page, slider, value, sentAsOf) {
  const resp = page.waitForResponse((res) => res.url().includes('/api/options/strategy-analytics')
    && (res.request().postDataJSON()?.as_of_days ?? null) === sentAsOf, { timeout: 15_000 });
  await slider.evaluate((el, v) => {
    el.value = String(v);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  }, value);
  await resp;
}

test('slider at 0 DTE: Today curve, dart and pill figures equal Exp, realised P&L included', async ({ page }) => {
  test.setTimeout(120_000);
  await loginAsAdmin(page);
  await page.clock.setFixedTime(new Date('2026-10-23T10:00:00+05:30'));
  await mockAll(page);
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30_000 });

  const card = page.locator('.opt-payoff').first();
  const slider = card.locator('input.payoff-dte-slider');
  await expect(slider).toBeVisible({ timeout: 30_000 });
  await expect(card.locator('.payoff-stats')).not.toHaveAttribute('data-leg-count', '0', { timeout: 15_000 });

  const today = card.locator('path[stroke="var(--algo-amber)"][stroke-width="1.75"]').first();
  const expiry = card.locator('path[stroke="var(--c-sky)"][stroke-dasharray="4 3"]').first();
  const gap = async () => (await today.getAttribute('d')) === (await expiry.getAttribute('d'));
  // The bottom pill label reads "Market / Model / Exp".
  const pill = card.locator('svg text', { hasText: ' / ' }).first();
  const figures = async () => ((await pill.textContent()) || '').split(' / ').map(num);
  const model = async () => (await figures())[1];
  // Live: Model P&L is broker-matched (the closed leg's realised P&L).
  await expect.poll(model, { timeout: 15_000 }).toBe(REALISED);
  expect(await gap()).toBe(false);

  await drag(page, slider, 0, 0);
  await expect.poll(gap, { timeout: 10_000 }).toBe(true);
  const want = EXP_AT_SPOT + REALISED;
  await expect.poll(figures, { timeout: 20_000 }).toEqual([want, want, want]);
  const cy = (cls) => card.locator(`circle.${cls}`).first().getAttribute('cy');
  expect(await cy('payoff-dart-today')).toBe(await cy('payoff-dart-expiry'));

  // Intermediate: realised still included, only time value separates the curves.
  await drag(page, slider, 2, 2);
  await expect.poll(model, { timeout: 10_000 }).toBe(want + 2 * TIME_VALUE);
  await expect.poll(async () => (await figures())[2]).toBe(want);

  // Reset restores the live broker-matched curve.
  await drag(page, slider, DTE, null);
  await expect.poll(model, { timeout: 10_000 }).toBe(REALISED);
});
