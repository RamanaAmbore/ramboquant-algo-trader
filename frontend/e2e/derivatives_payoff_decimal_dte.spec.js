/**
 * derivatives_payoff_decimal_dte.spec.js
 *
 * Payoff DTE slider, badge and readout are decimal (time to the contract's own
 * close / 24h). Live follows the clock; a moved slider holds until Reset; 0.0 is
 * a what-if on expiry day; after the close the readout is 0.0 with no slider.
 * Fully mocked, clock driven by page.clock.setFixedTime.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const SYM = 'NIFTY26DEC25000CE';
const EXPIRY = '2026-12-31';                 // index F&O: closes 15:30 IST
const SPOT = 25000;
const at = (hhmm, day = EXPIRY) => new Date(`${day}T${hhmm}:00+05:30`);
const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
const list = (rows) => ({ rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null });

async function mockAll(page, sent) {
  await page.route('**/api/quotes/stream', (r) => r.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
  await page.route('**/api/positions**', (r) => r.fulfill(json(list([{
    tradingsymbol: SYM, symbol: SYM, account: 'ZG0790', quantity: 25, average_price: 150,
    last_price: 170, pnl: 0, realised: 0, unrealised: 0, overnight_quantity: 25,
  }]))));
  await page.route('**/api/instruments**', (r) => r.fulfill(json({
    cycle_date: '2026-12-30', count: 1,
    items: [{ s: SYM, e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: EXPIRY, k: 25000 }],
  })));
  await page.route('**/api/holdings**', (r) => r.fulfill(json(list([]))));
  await page.route('**/api/watchlist**', (r) => r.fulfill(json({ watchlists: [], symbols: [] })));
  await page.route('**/api/simulator/status**', (r) => r.fulfill(json({ active: false })));
  await page.route('**/api/options/strategy-analytics**', (r) => {
    const asOf = r.request().postDataJSON()?.as_of_days ?? null;
    sent.push(asOf);
    const greeks = { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 };
    r.fulfill(json({
      underlying: 'NIFTY', expiry: EXPIRY, spot: SPOT, spot_prev_close: SPOT,
      spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
      legs: [{ symbol: SYM, qty: 25, strike: SPOT, opt_type: 'CE', greeks }],
      payoff: [20000, 24000, SPOT, 26000, 30000].map((spot) => {
        const exp = Math.max(0, spot - SPOT) * 25 - 3750;
        return { spot, expiry_value: exp, today_value: exp + (asOf === 0 ? 0 : 900) };
      }),
      risk: { breakevens: [] }, breakevens: [], days_to_expiry: 0.5, iv: 0.2, aggregate_greeks: greeks,
    }));
  });
}

async function open(page, now, sent) {
  await loginAsAdmin(page);
  await page.clock.setFixedTime(now);
  await mockAll(page, sent);
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30_000 });
  const card = page.locator('.opt-payoff').first();
  await expect(card.locator('.payoff-stats')).not.toHaveAttribute('data-leg-count', '0', { timeout: 30_000 });
  return card;
}

const readout = (card) => card.locator('.payoff-stats .ps-row')
  .filter({ has: card.page().locator('.ps-k', { hasText: /^DTE/ }) }).locator('.ps-v');

const drag = (slider, v) => slider.evaluate((el, value) => {
  el.value = String(value);
  el.dispatchEvent(new Event('input', { bubbles: true }));
}, v);

test('live DTE is decimal and follows the clock; a moved slider holds until Reset', async ({ page }) => {
  test.setTimeout(120_000);
  const sent = [];
  // 30.5h to the close = 1.27 days, shown rounded up.
  const card = await open(page, at('09:00', '2026-12-30'), sent);
  const slider = card.locator('input.payoff-dte-slider');
  const pill = card.locator('.payoff-dte-mode');

  await expect(pill).toHaveText('LIVE · 1.3 DTE');
  await expect(readout(card)).toHaveText('1.3');
  await expect(slider).toHaveAttribute('step', '0.1');

  await page.clock.setFixedTime(at('15:30', '2026-12-30'));
  await expect(pill).toHaveText('LIVE · 1.0 DTE', { timeout: 15_000 });
  await expect(slider).toHaveValue('1');

  await drag(slider, 0.6);
  await expect(pill).toHaveText('WHAT-IF · 0.6 DTE');
  await expect.poll(() => sent.at(-1)).toBe(0.6);

  await page.clock.setFixedTime(at('09:30'));   // 6h left = 0.25 -> 0.3
  await expect(readout(card)).toHaveText('0.3', { timeout: 15_000 });
  await expect(pill).toHaveText('WHAT-IF · 0.3 DTE');   // held pick, capped at the time left

  await card.locator('button.payoff-dte-reset').click();
  await expect(pill).toHaveText('LIVE · 0.3 DTE');
  await expect.poll(() => sent.at(-1)).toBeNull();
});

test('expiry day: 0.0 is a what-if with identical curves; after the close 0.0 and no slider', async ({ page }) => {
  test.setTimeout(120_000);
  const sent = [];
  const card = await open(page, at('13:00'), sent);     // 2.5h left
  const slider = card.locator('input.payoff-dte-slider');
  const pill = card.locator('.payoff-dte-mode');
  const today = card.locator('path[stroke="var(--algo-amber)"][stroke-width="1.75"]').first();
  const expiry = card.locator('path[stroke="var(--c-sky)"][stroke-dasharray="4 3"]').first();
  const same = async () => (await today.getAttribute('d')) === (await expiry.getAttribute('d'));

  await expect(pill).toHaveText('LIVE · 0.2 DTE');
  await drag(slider, 0);
  await expect(pill).toHaveText('WHAT-IF · 0.0 DTE');
  await expect.poll(() => sent.at(-1)).toBe(0);
  await expect.poll(same).toBe(true);

  await page.clock.setFixedTime(at('15:31'));
  await expect(readout(card)).toHaveText('0.0', { timeout: 15_000 });
  await expect(card.locator('.payoff-dte-shell')).toHaveCount(0);
  await expect.poll(() => sent.at(-1)).toBeNull();
});
