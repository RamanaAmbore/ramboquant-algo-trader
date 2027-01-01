/**
 * derivatives_row_ticket_exchange.spec.js
 *
 * A closed MCX row opened the order ticket with a hardcoded 'NFO' exchange, so
 * market depth read "Market closed" while MCX was open and an order could carry
 * the wrong exchange. The row's own exchange must reach the ticket, including
 * when the instruments cache does not list the contract.
 *
 * Quality dimensions: SSOT (asserts the real quote request), Perf (mocked),
 * Stale (reproduces the live report), Reuse (same mock idiom as the close
 * ground-truth spec), UX (no false "Market closed" line or rejection pill).
 *
 * Market status is the evening shape: MCX open, NFO closed, in live mode. Only
 * the closed-row (chart ticket) case fails on the code before the fix; the
 * open-row and right-click cases guard paths that already carried the row's
 * own exchange.
 */

import { FUTURE_EXPIRY } from './fixtures/futureExpiry.js';
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

test.setTimeout(60_000);

const SYM = 'GOLD26DEC125000CE';
const ACCOUNT = 'ZG0000';

function _ceRow(sym, qty, exchange) {
  return {
    tradingsymbol: sym, symbol: sym, exchange,
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account: ACCOUNT, source: 'live', strike: 125000, product: 'NRML',
  };
}

async function _mockEndpoints(page, qty = 0) {
  // The contract is not in the instruments cache: only the row knows it is MCX.
  const instruments = [{ s: 'NIFTY26DECFUT', e: 'NFO', t: 'FUT', ls: 50, ts: 0.05, u: 'NIFTY', x: FUTURE_EXPIRY }];
  await page.route('**/api/positions**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: [_ceRow(SYM, qty, 'MCX')], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
  }));
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: '2026-12-11', count: instruments.length, items: instruments }),
  }));
  await page.route('**/api/holdings**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
  }));
  await page.route('**/api/watchlist**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }),
  }));
  await page.route('**/api/options/strategy-analytics**', (route) => {
    const body = route.request().postDataJSON();
    const _greeks = { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 };
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        underlying: 'GOLD', spot: 150000, spot_prev_close: 149000,
        legs: (body?.legs ?? []).map((l) => ({ ...l, greeks: _greeks })),
        payoff: [{ spot: 150000, today_value: 750, expiry_value: 750 }],
        risk: { breakevens: [149000] }, breakevens: [149000],
        pnl_at_spot: 750, exp_pnl_at_spot: 750,
        dte: 10, iv: 0.18, aggregate_greeks: _greeks,
      }),
    });
  });

  // Pin "no sim running": the page reads the REAL /api/simulator/status and a sim
  // started on the shared dev backend flips it into SIM mode (mock book ignored).
  await page.route('**/api/simulator/status**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }) });
  });
  await page.route('**/api/quotes/stream**', (route) => route.fulfill({
    status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n',
  }));
}

/** Open the page in the evening (MCX open, NFO closed) with one GOLD option row. */
async function _openEvening(page, qty) {
  await loginAsAdmin(page);
  await mockMarketStatus(page, { nse_open: false, mcx_open: true });
  await _mockEndpoints(page, qty);
  await page.route('**/api/admin/execution/mode', (r) => r.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ mode: 'live', branch: 'main', allowed_modes: ['live'] }),
  }));
  const asked = [];
  page.on('request', (r) => {
    const u = new URL(r.url());
    const sym = u.searchParams.get('tradingsymbol') || u.searchParams.get('symbol');
    if (u.pathname.startsWith('/api/') && sym === SYM && u.searchParams.has('exchange')) {
      asked.push(u.searchParams.get('exchange'));
    }
  });
  await page.goto('/admin/derivatives?u=GOLD', { waitUntil: 'domcontentloaded' });
  const row = page.locator(`.cand-row[data-symbol="${SYM}"]`).first();
  await expect(row).toBeVisible({ timeout: 20_000 });
  return { row, asked };
}

/** The ticket shows nothing closed, and every quote request is on MCX. */
async function _expectMcxTicket(page, asked) {
  const overlay = page.locator('.canonical-modal-overlay[role="dialog"]');
  await expect(overlay).toBeVisible({ timeout: 10_000 });
  const tab = overlay.getByRole('tab', { name: /^(Ticket|Order)/ });
  if (await tab.count()) await tab.first().click();
  await expect.poll(() => asked.length, { timeout: 15_000 }).toBeGreaterThan(0);
  await expect(overlay.locator('.ot-lots-input').first()).toBeVisible({ timeout: 10_000 });
  await page.waitForTimeout(1500);   // the pill and depth line settle after the first quote
  expect([...new Set(asked)]).toEqual(['MCX']);
  await expect(page.getByText('Market closed · last LTP')).toHaveCount(0);
  await expect(page.getByText(/closed — live orders will be rejected/)).toHaveCount(0);
}

for (const [name, qty] of /** @type {const} */ ([['closed', 0], ['open', 100]])) {
  test(`a ${name} MCX row opens its ticket on MCX in the evening`, async ({ page }) => {
    const { row, asked } = await _openEvening(page, qty);
    await row.click();
    await _expectMcxTicket(page, asked);
  });

  test(`right-click Place order on a ${name} MCX row stays on MCX`, async ({ page }) => {
    const { row, asked } = await _openEvening(page, qty);
    await row.locator('.cand-sym').click({ button: 'right' });
    await page.getByRole('menuitem', { name: 'Place order' }).click();
    await _expectMcxTicket(page, asked);
  });
}

test('neither row ticket path guesses NFO', async () => {
  const src = (await import('node:fs')).readFileSync('src/routes/(algo)/admin/derivatives/+page.svelte', 'utf8');
  expect(src).not.toMatch(/candidate\.exchange \|\| 'NFO'/);
  expect(src).not.toMatch(/exchange:\s+'NFO',\s+defaultTab/);
});
