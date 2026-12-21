/**
 * P&L range payload with two segments, for the Segment breakdown table.
 *
 * fixtures/pnlRangeMock.js returns a single equity segment, so the striping
 * spec's "at least two rows to compare" guard skipped silently. This module
 * registers a later route for the same endpoint (Playwright prefers the most
 * recent registration) with the same PnlRangeResponse shape, adding a second
 * segment so alternating row backgrounds have an odd and an even row.
 *
 * Shape mirrors backend/api/routes/admin.py GET /api/admin/pnl/range.
 */
const DAILY = [
  { date: '2026-12-15', total_pnl: 12000, day_pnl: 1500, pct_change_from_start: 0.8 },
  { date: '2026-12-16', total_pnl: 15500, day_pnl: 3500, pct_change_from_start: 1.1 },
  { date: '2026-12-17', total_pnl: 9800, day_pnl: -5700, pct_change_from_start: 0.7 },
  { date: '2026-12-18', total_pnl: 18200, day_pnl: 8400, pct_change_from_start: 1.3 },
];

const BY_SEGMENT = [
  { segment: 'equity', total_pnl: 18200, day_pnl: 8400, n_rows: 4 },
  { segment: 'fo', total_pnl: 9100, day_pnl: -1200, n_rows: 6 },
];

/** @param {import('@playwright/test').Page} page */
export async function mockPnlRangeTwoSegments(page) {
  await page.route('**/api/admin/pnl/range**', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const q = new URL(route.request().url()).searchParams;
    const body = {
      from_date: q.get('from_date') || DAILY[0].date,
      to_date: q.get('to_date') || DAILY[DAILY.length - 1].date,
      segment: q.get('segment') || 'all',
      kind: q.get('kind') || 'all',
      by_segment: BY_SEGMENT,
      by_account: [{ account: 'ZG####', segment: 'equity', kind: 'holdings', total_pnl: 18200, day_pnl: 8400, n_rows: 4 }],
      by_symbol: [{ symbol: 'RELIANCE', segment: 'equity', total_pnl: 18200, day_pnl: 8400, n_rows: 4 }],
      daily_series: DAILY,
      summary: { total_pnl: 27300, day_pnl: 7200, n_dates: DAILY.length, n_accounts: 1 },
      start_capital: 1000000,
    };
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}
