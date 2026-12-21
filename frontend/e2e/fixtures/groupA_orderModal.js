/**
 * Deterministic order-modal environment for the legacy dashboard-launched
 * order-modal specs (order_modal_defaults_reflected, order_modal_depth_populated,
 * order_modal_symbol_resolved_to_future, order_modal_margin_cash_chip,
 * order_modal_screenshot).
 *
 * Those specs used to read `/api/accounts/` through `page.request` (which a
 * page.route cannot intercept) to learn the operator's default account and
 * default symbol, and used a live POST /api/auth/login. Behind the dead API
 * proxy both fail. This fixture:
 *   - pins the accounts envelope (GROUP_A_ACCOUNTS) on the page route AND
 *     exports it so the spec compares the modal against the same ground truth
 *     the app received (default account ZG0790, default symbol NIFTY);
 *   - installs the dashboard book (mockPulseEnv), the ticket envelope
 *     (mockTicketEnv: quote depth, preflight, paper mode) and the NFO
 *     instrument master (mockChainInstruments) so NIFTY resolves to its
 *     near-month future in the modal.
 */
import { mockPulseEnv } from './pulseEnv.js';
import { mockTicketEnv, TICKET_ACCT } from './ticketEnv.js';
import { mockChainInstruments } from './chainInstruments.js';

/** Ground truth for /api/accounts/ — the spec asserts the modal reflects it. */
export const GROUP_A_ACCOUNTS = {
  accounts: [{ account_id: TICKET_ACCT, display: TICKET_ACCT, country: 'IN' }],
  default_account: TICKET_ACCT,
  default_symbol: 'NIFTY',
};

/** @param {import('@playwright/test').Page} page */
export async function mockOrderModalEnv(page) {
  await mockPulseEnv(page);
  await mockTicketEnv(page);
  await page.route(/\/api\/accounts\/?(\?.*)?$/, (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(GROUP_A_ACCOUNTS),
  }));
  await mockChainInstruments(page);
}
