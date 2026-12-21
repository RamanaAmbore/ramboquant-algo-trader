/**
 * Dashboard chart-card data (row-1 NAV / Intraday tabs) for dashboard specs.
 *
 * Payload shapes mirror the backend:
 *   GET /api/charts/intraday-equity → {points: [{ts, day_pnl, cum_pnl, h_pnl, h_day, p_pnl, p_day}]}
 *   GET /api/nav/?days=N            → NavListResponse {rows: NavRow[], days}
 *     (NavRow: as_of_date, nav, cash_total, positions_mtm, holdings_mtm, accounts_snapshot, note)
 *
 * Without these the NAV tab fails into its error strip (500 behind the dead
 * proxy), and that error state shifts the row-1 chart layout. Specs that
 * assert the dashboard's steady-state layout need the success payloads.
 */

function intradayPoints() {
  const base = Date.UTC(2026, 11, 18, 4, 0, 0); // ~09:30 IST
  const pts = [];
  for (let i = 0; i < 12; i++) {
    const wobble = Math.sin(i / 2) * 4000;
    pts.push({
      ts: new Date(base + i * 15 * 60 * 1000).toISOString(),
      day_pnl: 1000 + i * 500 + wobble,
      cum_pnl: 20000 + i * 300 - wobble,
      h_pnl: 15000 + i * 200,
      h_day: 300 + i * 50,
      p_pnl: 5000 + i * 100,
      p_day: 200 + i * 40,
    });
  }
  return pts;
}

function navRows() {
  return Array.from({ length: 20 }, (_, i) => ({
    as_of_date: new Date(Date.UTC(2026, 10, 20 + i)).toISOString().slice(0, 10),
    nav: 1000000 + i * 5000,
    cash_total: 200000,
    positions_mtm: 500000,
    holdings_mtm: 300000,
    accounts_snapshot: ['ZG####'],
    note: null,
  }));
}

/** @param {import('@playwright/test').Page} page */
export async function mockDashboardCharts(page) {
  await page.route('**/api/charts/intraday-equity**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ points: intradayPoints() }),
  }));
  await page.route(/\/api\/nav\/\?days=/, (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ rows: navRows(), days: 90 }),
  }));
}
