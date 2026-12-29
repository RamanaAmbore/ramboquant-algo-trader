/**
 * derivatives_exp_pnl_tab_offset.spec.js (issue 167)
 *
 * The payoff chart's Exp P&L is the backend expiry curve (built from ALL the
 * candidate legs) plus the booked offset of closed pieces. The offset must use
 * that same leg set on every Legs-card view: the Exp Close tab lists only the
 * expiring plan legs, and reading it there dropped the booked loss of a partly
 * bought-back next-month future. All APIs mocked, synthetic numbers.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

test.setTimeout(60_000);

const ACC1 = 'ZG0001';
const ACC2 = 'ZG0002';
const FUT = 'GOLDM27JANFUT';
const OPT = 'GOLDM26DEC150000CE';
const OPT_KEY = 'Z1####|MCX|GOLDM26DEC150000CE|NRML';
const ENTRY = 150000;
const EXIT = 151000;
const LTP = 151000; // future and underlying spot
// Open legs at that spot: option -50,000, futures -70,000 and -10,000.
const CURVE_EXPIRY = -130000;
const BOOKED = (ENTRY - EXIT) * 70 + (ENTRY - EXIT) * 10; // -80,000 over two accounts
const EXPECTED = CURVE_EXPIRY + BOOKED; // -2,10,000

/** Short future carried overnight, half bought back today (broker: realised 0). */
function futRow(account, overnight, bought) {
  const open = overnight - bought;
  const pnl = (ENTRY - EXIT) * bought + (ENTRY - LTP) * open;
  return {
    tradingsymbol: FUT, symbol: FUT, exchange: 'MCX', product: 'NRML', account,
    quantity: -open, overnight_quantity: -overnight,
    day_buy_quantity: bought, day_buy_value: bought * EXIT, day_sell_quantity: 0, day_sell_value: 0,
    average_price: ENTRY, last_price: LTP, prev_close: 150800, prev_settlement_pnl: pnl + 5000, model_day_pnl: -3000,
    pnl, realised: 0, unrealised: pnl, leg_key: `${account}|${FUT}`,
  };
}

const OPT_ROW = {
  tradingsymbol: OPT, symbol: OPT, exchange: 'MCX', product: 'NRML', account: ACC1,
  quantity: -100, overnight_quantity: -100, day_buy_quantity: 0, day_buy_value: 0,
  day_sell_quantity: 0, day_sell_value: 0, average_price: 500, last_price: 300,
  prev_close: 320, pnl: 20000, realised: 0, unrealised: 20000, leg_key: OPT_KEY, underlying_ltp: LTP,
  prev_settlement_pnl: 18000, model_day_pnl: 1500,
};

const PLAN = {
  generated_at: '2026-12-29T14:00:00Z',
  exchanges: [{
    exchange: 'MCX', status: 'ok', note: '', netting: true, close_utc: '2026-12-29T18:00:00Z', cycle: 1, pairs: [],
    legs: [{
      id: OPT_KEY, leg_key: OPT_KEY, account: 'Z1####', symbol: OPT, underlying: 'GOLDM', option_type: 'CE',
      strike: 150000, expiry: '2026-12-29', qty: -100, lots: -10, moneyness: 'ITM', depth_pct: 1, pair_id: null,
      residual_qty: 0, needs_close: true, reason: 'ITM - close before expiry', order_status: null,
    }],
  }],
};

async function _mock(page, curve = () => CURVE_EXPIRY) {
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  const book = (rows) => json({ rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null });
  await page.route('**/api/expiry/close-plan**', (r) => r.fulfill(json(PLAN)));
  await page.route('**/api/positions**', (r) => r.fulfill(book([futRow(ACC1, 140, 70), futRow(ACC2, 20, 10), OPT_ROW])));
  await page.route('**/api/holdings**', (r) => r.fulfill(book([])));
  await page.route('**/api/instruments**', (r) => r.fulfill(json({
    cycle_date: '2026-12-29', count: 2,
    items: [
      { s: OPT, e: 'MCX', t: 'CE', ls: 10, ts: 0.5, u: 'GOLDM', x: '2026-12-29', k: 150000 },
      { s: FUT, e: 'MCX', t: 'FUT', ls: 10, ts: 1, u: 'GOLDM', x: '2027-01-05' },
    ],
  })));
  await page.route('**/api/options/strategy-analytics**', (r) => r.fulfill(json({
    underlying: 'GOLDM', spot: LTP, spot_prev_close: 150800,
    spot_anchor_contract: 'GOLDM_TEST_ANCHOR', spot_source: 'futures',
    legs: [{ symbol: OPT, qty: -100, strike: 150000, opt_type: 'CE', greeks: { delta: -0.5, gamma: 0, theta: 1, vega: -1, rho: 0 } }],
    payoff: [0.9, 0.97, 1, 1.03, 1.1].map((k) => ({ spot: LTP * k, today_value: curve(LTP * k), expiry_value: curve(LTP * k) })),
    risk: { breakevens: [], max_profit: CURVE_EXPIRY, max_loss: CURVE_EXPIRY, pop: 0.5, ev: CURVE_EXPIRY },
    // POP needs a horizon and a volatility; both only used by the sloped-curve test.
    breakevens: [], iv_proxy: 0.2, days_to_expiry: 1, dte: 1, iv: 0.2,
    aggregate_greeks: { delta: 0, gamma: 0, theta: 0, vega: 0, rho: 0 },
  })));
  await page.route('**/api/watchlist**', (r) => r.fulfill(json({ watchlists: [], symbols: [] })));
  await page.route('**/api/simulator/status**', (r) => r.fulfill(json({ active: false })));
  await page.route('**/api/quotes/stream', (r) => r.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

/** "−2.10L" / "₹-2,10,000" -> -210000. */
function money(text) {
  const t = String(text || '').replace(/,/g, '');
  const m = t.match(/([\d.]+)\s*(Cr|K|L)?/i);
  if (!m) return NaN;
  const mult = { k: 1e3, l: 1e5, cr: 1e7 }[(m[2] || '').toLowerCase()] || 1;
  return (/[-−]/.test(t) ? -1 : 1) * parseFloat(m[1]) * mult;
}

const navExp = (page) => page.locator('.ps-strip').first().locator('.ps-agg').first().locator('.ps-exp').first();
const snapshotExp = (page) => page.locator('.byund-row:not(.byund-row-total)', {
  has: page.locator('.byund-und', { hasText: /^GOLDM$/ }),
}).locator(':scope > span').nth(6);
const legsTotalExp = (page) => page.locator('.cand-row-total > span[title^="Σ Exp P&L"]');

/** Exp P&L = the last of the pill's "Market / Model / Exp" figures. */
async function chartExpPnl(page) {
  const label = (await page.getByTestId('payoff-exp-pill-hit').getAttribute('aria-label')) || '';
  return money(label.split(' / ').pop());
}

async function open(page, curve) {
  await loginAsAdmin(page);
  await page.clock.setFixedTime(new Date('2026-12-29T19:30:00+05:30'));
  await mockMarketStatus(page);
  await _mock(page, curve);
  await page.goto('/admin/derivatives?u=GOLDM', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.cand-grid')).toBeVisible({ timeout: 15_000 });
  await expect(page.locator('.payoff-stats')).not.toHaveAttribute('data-leg-count', '0', { timeout: 20_000 });
}

/** Everything the payoff chart shows: text (stats, pills, chips), leg count,
 *  pill labels and the drawn geometry (curves, darts, breakeven lines). */
function chartState(page) {
  return page.locator('.card-body', { has: page.locator('.payoff-stats') }).evaluate((el) => ({
    text: el.innerText,
    legCount: el.querySelector('.payoff-stats')?.getAttribute('data-leg-count'),
    labels: [...el.querySelectorAll('.payoff-pill-hit')].map((b) => b.getAttribute('aria-label')),
    geometry: [...el.querySelectorAll('svg path, svg line, svg circle, svg rect')].map((n) =>
      ['d', 'x1', 'x2', 'y1', 'y2', 'cx', 'cy', 'x', 'y', 'width', 'height']
        .map((a) => n.getAttribute(a) ?? '').join(' ')),
  }));
}

async function view(page, name) {
  await page.locator('#opt-legs-view').click();
  await page.getByRole('option', { name }).click();
}

test.describe('Payoff Exp P&L is the same on every Legs view (#167)', () => {
  test('booked loss of a partly bought-back future survives the Exp Close tab', async ({ page }) => {
    await open(page);

    await expect.poll(() => chartExpPnl(page), { timeout: 15_000 }).toBeCloseTo(EXPECTED, -3);
    const onLegs = await chartExpPnl(page);
    // Same booked loss on the three other surfaces.
    for (const surface of [legsTotalExp, snapshotExp, navExp]) {
      await expect.poll(async () => money(await surface(page).textContent()), { timeout: 10_000 })
        .toBeCloseTo(EXPECTED, -3);
    }

    await view(page, /^Exp Close/);
    await expect(page.locator('.cand-row[data-expiry-reason]')).toHaveCount(1, { timeout: 10_000 });
    await expect.poll(() => chartExpPnl(page)).toBe(onLegs);
    expect(money(await snapshotExp(page).textContent())).toBeCloseTo(EXPECTED, -3);
    expect(money(await navExp(page).textContent())).toBeCloseTo(EXPECTED, -3);

    await view(page, /^Legs/);
    await expect.poll(() => chartExpPnl(page)).toBe(onLegs);
  });

  test('no Legs view and no search text changes anything the chart shows', async ({ page }) => {
    // Sloped curve so breakevens, max P&L, POP and EV are real numbers.
    await open(page, (spot) => CURVE_EXPIRY + (spot - LTP) * 100);
    await expect.poll(() => chartExpPnl(page), { timeout: 15_000 }).toBeCloseTo(EXPECTED, -3);
    await expect(page.locator('[data-testid="ps-row-maxpl"]')).toHaveCount(1);
    await expect(page.getByTestId('payoff-day-pill-hit')).toHaveCount(1);
    let before;
    await expect.poll(async () => {
      const a = JSON.stringify(before);
      before = await chartState(page);
      return JSON.stringify(before) === a;
    }, { timeout: 15_000, intervals: [1000] }).toBe(true);

    const same = () => expect.poll(() => chartState(page)).toEqual(before);
    const card = page.locator('.opt-legs-card');
    for (const name of [/Paired \(/, /Exp Close \(/, /Legs \(/]) {
      await view(page, name);
      await same();
    }
    const search = card.locator('.grid-search-input');
    for (const name of [/Legs \(/, /Paired \(/, /Exp Close \(/]) {
      await view(page, name);
      // An empty search box closes on an outside click: reopen it.
      if (!(await search.isVisible())) await card.locator('.grid-search-btn').click();
      for (const q of ['JAN', 'NOMATCH', '']) {
        await search.fill(q);
        await same();
      }
    }
  });
});
