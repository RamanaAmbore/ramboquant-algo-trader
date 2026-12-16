/**
 * Pin the server market-status poll to "open" (or any state) so specs that
 * depend on market hours (RefreshButton tick pulse, LTP flash, etc.) do not
 * change behaviour with the wall clock (nights, weekends, holidays).
 * `marketHours.js` prefers the server status over its time-of-day fallback.
 */

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ nse_open?: boolean, mcx_open?: boolean }} [opts]
 */
export async function mockMarketStatus(page, { nse_open = true, mcx_open = true } = {}) {
  await page.route('**/api/market/status', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      nse_open,
      mcx_open,
      any_open: nse_open || mcx_open,
      is_holiday: false,
      checked_at: new Date().toISOString(),
    }),
  }));
}
