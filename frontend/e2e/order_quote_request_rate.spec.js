/**
 * Order screens: requests to the broker-backed endpoints are counted while the
 * quote keeps moving. Price requests queue at the broker (about 1/s), so a
 * duplicate or price-driven request delays orders.
 *
 *  - an untouched LIMIT price that drifts must not re-run preflight per tick
 *  - a typed price must still re-run it
 *  - a quote slower than the 2 s cadence must still fill the ladder, one
 *    request at a time
 *  - the chain tab must not abort and re-issue a slow chain request
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockTicketEnv, openOrdersTicket, pickSideAndQty } from './fixtures/ticketEnv.js';
import { mockChainInstruments } from './fixtures/chainInstruments.js';

/** Depth quote whose price drifts 0.05 per call; `delayMs` models broker queueing. */
async function mockMovingQuote(page, stats, delayMs = 0, priceAt = (n) => 25100 + 0.05 * n) {
  let n = 0;
  await page.route(/\/api\/quote\/?\?/, async (route) => {
    const px = priceAt(n++);
    stats.quote.push(Date.now());
    stats.open += 1;
    stats.maxOpen = Math.max(stats.maxOpen, stats.open);
    if (delayMs) await new Promise((r) => setTimeout(r, delayMs));
    stats.open -= 1;
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
      ltp: px, bid: px - 0.05, ask: px + 0.05, tick_size: 0.05,
      depth_buy: [{ price: px - 0.05, quantity: 75, orders: 1 }],
      depth_sell: [{ price: px + 0.05, quantity: 75, orders: 1 }],
      ohlc: { close: 25000 },
    }) }).catch(() => {});
  });
}

async function setup(page, delayMs = 0, priceAt = undefined) {
  const stats = { quote: [], preflight: [], chain: [], open: 0, maxOpen: 0 };
  await loginAsAdmin(page);
  await mockTicketEnv(page);
  await mockChainInstruments(page);
  await mockMovingQuote(page, stats, delayMs, priceAt);
  await page.route('**/api/orders/preflight*', async (route) => {
    stats.preflight.push(route.request().postDataJSON());
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
      ok: true, blocked: [], diagnostics: { basket_margin_used: 12345, available_margin: 999999, margin_shortfall: 0 },
    }) });
  });
  await openOrdersTicket(page, { mock: false });
  return stats;
}

test.describe('order screens: broker request rate', () => {
  test('a drifting auto-filled price does not re-run preflight on every tick', async ({ page }, info) => {
    const stats = await setup(page);
    await pickSideAndQty(page, 'BUY');
    await expect.poll(() => stats.preflight.length, { timeout: 20_000 }).toBeGreaterThan(0);
    await page.waitForTimeout(1_500);
    const p0 = stats.preflight.length;
    const q0 = stats.quote.length;
    await page.waitForTimeout(12_000);
    const preflights = stats.preflight.length - p0;
    const quotes = stats.quote.length - q0;
    console.log(`[rate] ${info.project.name} 12s: quote=${quotes} preflight=${preflights}`);
    expect(quotes).toBeGreaterThan(2);
    expect(quotes).toBeLessThanOrEqual(7);
    expect(preflights).toBeLessThanOrEqual(1);
    // The figure was priced at an earlier quote: it is marked, not shown as current.
    await expect(page.getByText(/12,345\*|12\.3k\*/i).first()).toBeVisible();

    // A typed price is an order input: preflight runs again with it.
    const price = page.locator('#ot-price');
    const p1 = stats.preflight.length;
    await price.fill('24000');
    await expect.poll(() => stats.preflight.length, { timeout: 10_000 }).toBeGreaterThan(p1);
    expect(stats.preflight.at(-1).price).toBe(24000);

    // Back to the quote: re-priced at once, not after the re-price gap.
    await page.getByRole('button', { name: 'Reset price to depth' }).click();
    await expect.poll(() => stats.preflight.at(-1).price, { timeout: 3_000 }).toBeGreaterThan(25000);
  });

  test('a small premium moving over 1% per quote does not re-run preflight every few seconds', async ({ page }, info) => {
    // Rs 50 premium stepping 1.5% up and down: every quote is a material move.
    const stats = await setup(page, 0, (n) => 50 + 0.75 * (n % 2));
    await pickSideAndQty(page, 'BUY');
    await expect.poll(() => stats.preflight.length, { timeout: 20_000 }).toBeGreaterThan(0);
    await page.waitForTimeout(1_500);
    const p0 = stats.preflight.length;
    await page.waitForTimeout(24_000);
    const preflights = stats.preflight.length - p0;
    console.log(`[rate] ${info.project.name} small premium 24s: preflight=${preflights}`);
    expect(preflights).toBeLessThanOrEqual(2);
  });

  test('a quote slower than the poll cadence fills the ladder without overlapping requests', async ({ page }, info) => {
    const stats = await setup(page, 3_000);
    await page.waitForTimeout(10_000);
    console.log(`[rate] ${info.project.name} slow quote: requests=${stats.quote.length} maxConcurrent=${stats.maxOpen}`);
    expect(stats.maxOpen).toBe(1);
    await expect(page.locator('.ot-depth').getByText(/25,?100/).first()).toBeVisible();
  });

  test('a slow chain request is awaited, not aborted and re-issued', async ({ page }, info) => {
    const stats = await setup(page);
    await page.route(/\/api\/options\/chain-quotes\?.*prices=1/, async (route) => {
      stats.chain.push(Date.now());
      await new Promise((r) => setTimeout(r, 13_000));
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [] }) }).catch(() => {});
    });
    await page.locator('[role="tab"]').filter({ hasText: /chain/i }).first().click();
    await expect.poll(() => stats.chain.length, { timeout: 20_000 }).toBeGreaterThan(0);
    await page.waitForTimeout(1_000);
    const q0 = stats.quote.length;
    await page.waitForTimeout(11_500);
    console.log(`[rate] ${info.project.name} chain 12.5s: chain=${stats.chain.length} ticketQuote=${stats.quote.length - q0}`);
    expect(stats.chain.length).toBe(1);
    expect(stats.quote.length - q0).toBe(0);
  });
});
