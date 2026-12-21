/**
 * Code-metrics catalog mock for /admin/metrics specs (Code tab).
 *
 * Payload shapes mirror `backend/api/routes/metrics.py`:
 *   GET /api/admin/code-metrics/?limit&offset → MetricsListResponse {rows, total}
 *   GET /api/admin/code-metrics/trends?metric= → TrendResponse {metric, points}
 * where each row is a MetricsSnapshotRow (raw_payload omitted from the list).
 *
 * Without this the page shows "No snapshots yet" (or an error) behind the dead
 * API proxy, so the metric-label table headers and tile InfoHints never render.
 */

/** One list row — every MetricsSnapshotRow field, with realistic values. */
export const CODE_METRICS_ROW = {
  id: 1,
  release_tag: 'v2026.12.20',
  captured_at: '2026-12-20T10:00:00+05:30',
  git_sha: 'abc1234',
  backend_loc: 52000,
  backend_complexity_avg: 4.2,
  backend_complexity_max: 31,
  backend_duplicated_lines: 120,
  backend_stale_count: 3,
  backend_coverage_pct: 47.5,
  frontend_loc: 38000,
  frontend_complexity_avg: 2.9,
  frontend_complexity_max: 22,
  frontend_duplicated_lines: 80,
  frontend_stale_count: 2,
  frontend_coverage_pct: null,
  bug_count_since_last_release: 4,
  per_page_latency_ms: null,
  test_response_times: null,
  notes: null,
};

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ rows?: object[] }} [opts]
 */
export async function mockCodeMetrics(page, { rows = [CODE_METRICS_ROW] } = {}) {
  await page.route('**/api/admin/code-metrics/**', async (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/trends')) {
      const metric = url.searchParams.get('metric') || '';
      const points = rows.map((r) => ({
        release_tag: r.release_tag,
        captured_at: r.captured_at,
        value: typeof r[metric] === 'number' ? r[metric] : null,
      }));
      return route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ metric, points }),
      });
    }
    const tail = url.pathname.replace(/^.*\/api\/admin\/code-metrics\/?/, "");
    if (tail) {
      // Detail: GET /code-metrics/{release_tag} → MetricsDetailResponse {row, raw_payload}
      const row = rows.find((r) => r.release_tag === decodeURIComponent(tail)) || rows[0];
      return route.fulfill({
        status: 200, contentType: "application/json",
        body: JSON.stringify({ row, raw_payload: null }),
      });
    }
    return route.fulfill({
      status: 200, contentType: "application/json",
      body: JSON.stringify({ rows, total: rows.length }),
    });
  });
  // Trailing-slash list URL (`/admin/code-metrics/?limit=..`) is covered by the
  // glob above; the bare-path route is the same handler, so nothing else needed.
}
