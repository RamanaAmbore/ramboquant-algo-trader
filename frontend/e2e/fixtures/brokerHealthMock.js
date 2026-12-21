/**
 * Deterministic broker connectivity envelope for specs that need the navbar
 * broker chip (AlgoShellBrokerChip) to render. The chip is only mounted once
 * the signed-in session has at least one loaded broker account
 * (`$connStatus.total > 0`, fed by GET /api/admin/brokers), and its colour and
 * the BrokerHealthBadge modal read GET /api/admin/broker-health. Both shapes
 * mirror backend/api/routes/health.py (BrokerHealthResponse /
 * BrokerAccountHealth) and the admin brokers listing the basket specs already
 * use, so the chip reflects a healthy, single-account session.
 */

export const BROKER_ACCT = 'ZG0790';

/** @param {import('@playwright/test').Page} page */
export async function mockBrokerHealthEnv(page) {
  await page.route('**/api/admin/brokers**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify([{ account: BROKER_ACCT, broker: 'kite', loaded: true }]),
  }));
  await page.route('**/api/admin/broker-health**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      accounts: [{
        account: BROKER_ACCT, broker: 'kite', state: 'green', reason: 'connected',
        last_good_at: null, last_check_at: null, is_active_ticker: true,
        circuit_state: 'closed', consecutive_fail_count: 0, circuit_open_until: null,
        is_active: true,
      }],
      groww_entitlement_denied: {},
      primary_market_data_account: BROKER_ACCT,
      ticker_idle: false,
      ticker_idle_reason: '',
    }),
  }));
}
