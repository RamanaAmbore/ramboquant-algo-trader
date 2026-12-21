/**
 * P&L range + benchmark mock for the Dashboard Performance card (PnlAnalysis).
 *
 * Payload shapes mirror `backend/api/routes/admin.py`:
 *   GET /api/admin/pnl/range      → PnlRangeResponse
 *   GET /api/admin/pnl/benchmarks → PnlBenchmarkResponse {from_date, to_date, series}
 *
 * PnlAnalysis renders its chart-card header only once `/pnl/range` resolves
 * with a payload (`{#if data}`); behind the dead proxy that never happens, so
 * the "Performance — % from" header and NIFTY 50 benchmark chip never mount.
 * The request's own from/to are echoed back so any preset range is served.
 */

const DAILY = [
  { date: '2026-12-15', total_pnl: 12000, day_pnl: 1500, pct_change_from_start: 0.8 },
  { date: '2026-12-16', total_pnl: 15500, day_pnl: 3500, pct_change_from_start: 1.1 },
  { date: '2026-12-17', total_pnl: 9800, day_pnl: -5700, pct_change_from_start: 0.7 },
  { date: '2026-12-18', total_pnl: 18200, day_pnl: 8400, pct_change_from_start: 1.3 },
];

/** @param {import('@playwright/test').Page} page */
export async function mockPnlRange(page) {
  await page.route('**/api/admin/pnl/range**', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const q = new URL(route.request().url()).searchParams;
    const body = {
      from_date: q.get('from_date') || DAILY[0].date,
      to_date: q.get('to_date') || DAILY[DAILY.length - 1].date,
      segment: q.get('segment') || 'all',
      kind: q.get('kind') || 'all',
      by_segment: [{ segment: 'equity', total_pnl: 18200, day_pnl: 8400, n_rows: 4 }],
      by_account: [{ account: 'ZG####', segment: 'equity', kind: 'holdings', total_pnl: 18200, day_pnl: 8400, n_rows: 4 }],
      by_symbol: [{ symbol: 'RELIANCE', segment: 'equity', total_pnl: 18200, day_pnl: 8400, n_rows: 4 }],
      daily_series: DAILY,
      summary: { total_pnl: 18200, day_pnl: 8400, n_dates: DAILY.length, n_accounts: 1 },
      start_capital: 1000000,
    };
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });

  await page.route('**/api/admin/pnl/benchmarks**', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const q = new URL(route.request().url()).searchParams;
    const symbols = (q.get('symbols') || 'NIFTY 50').split(',').filter(Boolean);
    const series = symbols.map((name) => ({
      symbol: name,
      name,
      closes: DAILY.map((d) => ({ date: d.date, close: 24000, pct_change_from_start: d.pct_change_from_start / 2 })),
    }));
    const body = {
      from_date: q.get('from_date') || DAILY[0].date,
      to_date: q.get('to_date') || DAILY[DAILY.length - 1].date,
      series,
    };
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}
