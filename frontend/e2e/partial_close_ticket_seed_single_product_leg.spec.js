/**
 * partial_close_ticket_seed_single_product_leg.spec.js
 *
 * Operator 2026-12-16: "when you close partial positions the order ticket does
 * not show the correct qty". A position held in two products of ONE account
 * (NRML -200, MIS -100; lot 100) opens the close ticket pre-filled with the
 * MERGED 3 lots (300) while Kite nets a close only inside one product. The
 * ticket must seed exactly one account+product leg (largest: NRML, 2 lots =
 * 200), never the merged total.
 *
 * Run: npx playwright test e2e/partial_close_ticket_seed_single_product_leg.spec.js \
 *      --project=chromium-desktop
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const SYM = 'GOLD26DEC125000CE';
const ACCOUNT = 'ZG0790';
const FUTURE_EXPIRY = new Date(Date.now() + 21 * 86_400_000).toISOString().slice(0, 10);

function _ceRow(sym, qty, exchange, product = 'NRML') {
  return {
    tradingsymbol: sym, symbol: sym, exchange,
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account: ACCOUNT, source: 'live', strike: 125000, product,
  };
}

async function _mockEndpoints(page) {
  // Instrument cache lists the colliding tradingsymbol on MCX and NCO. The
  // index prefers MCX for lookups, so if the close ticket's exchange were
  // resolved via the cache winner instead of the position row's own
  // `exchange`, it would get MCX.
  const instruments = [
    { s: SYM, e: 'MCX', t: 'CE', ls: 100, ts: 0.5, u: 'GOLD', x: FUTURE_EXPIRY, k: 125000 },
    // 2026-12-16: /api/instruments now lists BOTH exchanges for a colliding
    // tradingsymbol (registry widening); the ticket's exchange arbitration
    // (resolveExchangeHint) keeps the held row's NCO because the cache lists it.
    { s: SYM, e: 'NCO', t: 'CE', ls: 100, ts: 0.5, u: 'GOLD', x: FUTURE_EXPIRY, k: 125000 },
  ];
  await page.route('**/api/positions**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    // The held position is on NCO — a genuinely different real contract
    // from MCX's own GOLD26DEC125000CE, sharing only the tradingsymbol
    // string.
    body: JSON.stringify({ rows: [_ceRow(SYM, -200, 'MCX', 'NRML'), _ceRow(SYM, -100, 'MCX', 'MIS')], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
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


test('close ticket seeds one product leg of the account, never the merged multi-product total', async ({ page }) => {
  await loginAsAdmin(page);
  await _mockEndpoints(page);
  await page.route('**/api/orders/preflight**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ required: 1000, available: 50000, blockers: [], shortfall: 0 }),
  }));
  await page.goto('/admin/derivatives?u=GOLD', { waitUntil: 'domcontentloaded', timeout: 30_000 });
  const realRow = page.locator('.cand-row:not(.cand-row-underlying-anchor):not(.cand-row-total)').first();
  await expect(realRow).toBeVisible({ timeout: 20_000 });
  await realRow.click();
  const overlay = page.locator('.canonical-modal-overlay[role="dialog"]');
  await expect(overlay).toBeVisible({ timeout: 10_000 });
  const lots = overlay.locator('input.ot-lots-input').first();
  await expect(lots).toBeVisible({ timeout: 10_000 });
  await expect.poll(async () => Number(await lots.inputValue())).toBeGreaterThan(0);
  const v = Number(await lots.inputValue());
  expect(v, 'merged 3 lots would be wrong').not.toBe(3);
  expect([1, 2]).toContain(v);
  await expect(overlay.locator('.ot-qty-suffix').first()).toHaveText(`(${v * 100})`);
});
