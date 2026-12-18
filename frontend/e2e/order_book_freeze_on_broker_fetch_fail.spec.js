/**
 * OrderBook freezes to last-known-good rows when the broker fetch fails.
 *
 * Fully mocked (2026-12-17): the broker order book is served from a fixed
 * fixture, then flipped to HTTP 500. The OrderBook poller (3 s cadence) is
 * observed through the failing responses themselves, so the assertion runs
 * after at least one failed poll has landed, not after a fixed sleep. The
 * spec used to read the live dev book and sleep 2.5 s / 4 s.
 */
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const _NOW_ISO = '2026-09-30T04:30:00.000Z';

const _BROKER_ROWS = [
  { order_id: 'B7001', account: 'T1', exchange: 'NFO', tradingsymbol: 'RBQ-FREEZE-A',
    transaction_type: 'BUY', quantity: 50, pending_quantity: 50, filled_quantity: 0,
    price: 100, trigger_price: 0, average_price: 0, status: 'OPEN',
    order_type: 'LIMIT', product: 'MIS', variety: 'regular',
    order_timestamp: '2026-09-30 09:00:00' },
  { order_id: 'B7002', account: 'T1', exchange: 'NFO', tradingsymbol: 'RBQ-FREEZE-B',
    transaction_type: 'SELL', quantity: 75, pending_quantity: 75, filled_quantity: 0,
    price: 210, trigger_price: 0, average_price: 0, status: 'OPEN',
    order_type: 'LIMIT', product: 'MIS', variety: 'regular',
    order_timestamp: '2026-09-30 09:05:00' },
];

test('OrderBook freezes to last-known-good rows when the broker fetch fails', async ({ page }) => {
  test.setTimeout(60_000);
  await loginAsAdmin(page);
  await mockMarketStatus(page);
  await page.clock.setFixedTime(new Date(_NOW_ISO));

  let brokerFails = false;
  let failedPolls = 0;
  await page.route((url) => new URL(url).pathname === '/api/orders/', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    if (brokerFails) {
      failedPolls += 1;
      return route.fulfill({ status: 500, contentType: 'text/plain', body: 'simulated broker fetch failure' });
    }
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: _BROKER_ROWS, refreshed_at: new Date().toISOString() }),
    });
  });
  await page.route('**/api/orders/algo/recent**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: '[]',
  }));
  await page.route('**/api/orders/events/recent**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: '[]',
  }));
  await page.route('**/api/orders/gtts**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ gtts: [], count: 0 }),
  }));

  await page.goto('/orders', { waitUntil: 'domcontentloaded' });

  const cards = page.locator('.oc-book-grid .order-card');
  await expect(cards).toHaveCount(2, { timeout: 20_000 });
  const snapshot = () => cards.evaluateAll(
    (els) => els.map((el) => (el.getAttribute('data-status') || '') + '|' + (el.textContent?.slice(0, 60) || '')),
  );
  const beforeIds = await snapshot();

  // Flip the broker fetch to failing, then wait for at least one real failed
  // poll to land before asserting the rows stayed put.
  brokerFails = true;
  await expect.poll(() => failedPolls, { timeout: 30_000 }).toBeGreaterThanOrEqual(1);

  await expect(cards).toHaveCount(2);
  expect(await snapshot(), 'row identities must stay frozen across a failed broker-fetch poll').toEqual(beforeIds);
});
