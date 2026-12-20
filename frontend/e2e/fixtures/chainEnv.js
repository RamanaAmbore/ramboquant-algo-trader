/**
 * Deterministic Chain-tab environment for /orders (NIFTY, nearest expiry).
 *
 * Installs every backend call the Chain tab + SymbolPanel submit path makes
 * on the way from a NIFTY seed to a staged, submittable ATM leg, so the spec
 * never depends on live spot, live chain quotes, the live instrument master
 * or a live broker account:
 *   - /api/instruments       → chainInstrumentItems() (lot sizes, expiries)
 *   - /api/options/spot      → fixed spot (default 24000 → ATM is 24000)
 *   - /api/options/chain-quotes → a 20000..28000 ladder whose symbols are the
 *     fixture's own contracts (an unknown symbol is refused at submit as
 *     "Lot size unresolved")
 *   - /api/orders/spread-check, /api/orders/basket/margin → answered locally
 *   - the order-ticket envelope (accounts, quote depth, preflight, mode) via
 *     mockTicketEnv, and live ticks blocked
 *
 * Callers add their own page.route for /api/positions and /api/orders/basket.
 */
import { expect } from '@playwright/test';
import { blockLiveTicks } from './derivMock.js';
import { mockTicketEnv } from './ticketEnv.js';
import { mockChainInstruments, fixtureOption } from './chainInstruments.js';

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ spot?: number }} [opts]
 */
export async function mockChainEnv(page, { spot = 24000 } = {}) {
  await blockLiveTicks(page);
  await mockTicketEnv(page);
  await mockChainInstruments(page);
  await page.route('**/api/options/spot**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ underlying: 'NIFTY', spot, spot_source: 'mock', prev_close: spot }),
  }));
  // The pre-submit spread gate and the basket margin strip both hit the
  // backend; answer them so submit is never held by a live broker call.
  await page.route('**/api/orders/spread-check**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ ok: true, spread_pct: 0.4, bid: 120.5, ask: 121, basis: 'mid' }),
  }));
  await page.route('**/api/orders/basket/margin**', (route) => {
    const groups = route.request().postDataJSON()?.groups || [];
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        groups: groups.map((g) => ({ account: g.account, required: 50000, available: 400000, shortfall: 0, error: null })),
      }),
    });
  });
  // Ladder symbols are the instrument fixture's own nearest-expiry contracts.
  const expiry = fixtureOption('NIFTY', 0, 24000, 'CE').x;
  await page.route('**/api/options/chain-quotes**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      underlying: 'NIFTY', expiry, exchange: 'NFO',
      rows: Array.from({ length: 161 }, (_, i) => 20000 + i * 50).map((k) => {
        const ce = fixtureOption('NIFTY', 0, k, 'CE');
        const pe = fixtureOption('NIFTY', 0, k, 'PE');
        return {
          k: String(k),
          ce_sym: ce.s, ce_ls: ce.ls, ce_bid: 120.5, ce_ask: 121, ce_depth_available: true,
          pe_sym: pe.s, pe_ls: pe.ls, pe_bid: 85, pe_ask: 85.5, pe_depth_available: true,
        };
      }),
    }),
  }));
}

/**
 * Open NIFTY's Chain tab through the real order-entry shell (/orders).
 * @param {import('@playwright/test').Page} page
 */
export async function openOrdersChain(page) {
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
  const symInput = page.locator('.ssi-input').first();
  await expect(symInput).toBeVisible({ timeout: 15_000 });
  await symInput.fill('NIFTY');
  const sugg = page.locator('.ssi-drop .ssi-row').first();
  await expect(sugg).toBeVisible({ timeout: 10_000 });
  await sugg.click({ force: true });
  const chainTab = page.getByRole('tab', { name: /Chain/i }).first();
  await expect(chainTab).toBeEnabled({ timeout: 15_000 });
  await chainTab.click();
  await expect(page.locator('.oct-root').first()).toBeVisible({ timeout: 15_000 });
}
