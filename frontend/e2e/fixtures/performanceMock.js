import { mockMarketStatus } from './marketStatus.js';

export const NOW = () => new Date().toISOString();
const NAV_ROW = {
  account: 'ZG####', cash: 500000, pos_m2m: -8000, holdings_mtm: 94000, cumulative_realized_pnl: 500,
  nav_cash: 500500, nav_positions: -8000, nav: 592500,
};
const NAV_TOTAL = { ...NAV_ROW, account: 'TOTAL' };
const FUNDS_ROW = { account: 'ZG####', avail_margin: 50000, used_margin: 25000, cash: 100000,
  available_funds: 50000, available_cash: 100000, collateral: 0, option_premium: 0, live_cash: 100000 };

/** Deterministic public /performance data: one NAV row per account plus TOTAL,
 *  a funds row, and empty positions/holdings. Masked accounts, as the public page serves them. */
export async function mockPerformanceData(page) {
  await mockMarketStatus(page);
  const json = (body) => (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route(/\/api\/nav\/by-account\/?(\?.*)?$/, json({ rows: [NAV_ROW], total: NAV_TOTAL, refreshed_at: NOW(), stale_accounts: [] }));
  await page.route(/\/api\/funds\/?(\?.*)?$/, json({ rows: [FUNDS_ROW], refreshed_at: NOW(), stale_accounts: [] }));
  await page.route(/\/api\/holdings\/?(\?.*)?$/, json({ rows: [], summary: [], refreshed_at: NOW(), source: 'snapshot', as_of: null }));
  // Historical realized P&L (fetched once on mount): an empty series, not a load error.
  await page.route(/\/api\/admin\/history\/pnl-by-account-month/, json({ rows: [], accounts: [], months: [], refreshed_at: NOW() }));
  await page.route(/\/api\/positions\/?(\?.*)?$/, json({ rows: [], summary: [], refreshed_at: NOW(), source: 'snapshot', as_of: null }));
}
