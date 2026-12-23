/**
 * Two-account order feed for the activity-surface specs.
 *
 * The account dropdown (ActivityAccountSelect) renders only when the loaded
 * order rows span more than one account, so the specs that assert it needs a
 * deterministic multi-account feed rather than whatever the backend returns.
 * Account codes are synthetic (T1/T2), never real broker ids.
 */

// 2026-09-30 10:00 IST — keeps every row inside that day's 08:00 IST session.
export const ACTIVITY_NOW_ISO = '2026-09-30T04:30:00.000Z';

const BROKER_ROWS = [
  { order_id: 'A1001', account: 'T1', exchange: 'NFO', tradingsymbol: 'RBQ-ACT1',
    transaction_type: 'BUY', quantity: 50, pending_quantity: 50, filled_quantity: 0,
    price: 100, trigger_price: 0, average_price: 0, status: 'OPEN',
    order_type: 'LIMIT', product: 'MIS', variety: 'regular',
    order_timestamp: '2026-09-30 09:05:00' },
  { order_id: 'A1002', account: 'T2', exchange: 'NFO', tradingsymbol: 'RBQ-ACT2',
    transaction_type: 'SELL', quantity: 25, pending_quantity: 25, filled_quantity: 0,
    price: 200, trigger_price: 0, average_price: 0, status: 'OPEN',
    order_type: 'LIMIT', product: 'MIS', variety: 'regular',
    order_timestamp: '2026-09-30 09:10:00' },
];

/**
 * Mock the order endpoints with a two-account feed and pin the clock.
 * Call after loginAsAdmin(page), before page.goto().
 * @param {import('@playwright/test').Page} page
 */
export async function mockTwoAccountOrders(page) {
  await page.clock.setFixedTime(new Date(ACTIVITY_NOW_ISO));
  await page.route('**/api/orders/**', async (route) => {
    const req = route.request();
    if (req.method() !== 'GET') { await route.continue(); return; }
    const url = req.url();
    const json = (body) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify(body),
    });
    if (url.includes('/orders/gtts')) return json({ gtts: [], count: 0 });
    if (url.includes('/orders/chases/active')) return json([]);
    if (url.includes('/orders/algo/recent')) return json([]);
    if (/\/api\/orders\/?(\?.*)?$/.test(url)) {
      return json({ rows: BROKER_ROWS, refreshed_at: new Date().toISOString() });
    }
    return route.continue();
  });
}
