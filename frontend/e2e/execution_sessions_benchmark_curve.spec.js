/**
 * execution_sessions_benchmark_curve.spec.js
 *
 * Sprint 30 (frontend half) — SessionsList.svelte's expandable detail
 * view overlays a buy-and-hold benchmark line on the completed-session
 * equity curve when `summary.benchmark_curve` is populated
 * (backend/api/algo/mode_session_summary.py's new key). Extends
 * execution_sessions_equity_curve.spec.js's own fixture/mock convention
 * rather than duplicating it.
 *
 * Five quality dimensions:
 *  SSOT   — one mocked /sessions response drives both the strategy line
 *           and the benchmark overlay; EquityCurve's own `benchmarkPoints`
 *           branch is the SAME component/prop every unit-level regression
 *           pin (equityCurveBenchmarkOverlay.test.js) already covers.
 *  Perf   — route mock only; no real sim/replay driver spun up.
 *  Stale  — n/a (new surface).
 *  Reuse  — same loginAsAdmin + page.route mock convention as
 *           execution_sessions_equity_curve.spec.js.
 *  UX     — two visually distinct lines when both curves are populated;
 *           only the strategy line (no broken/empty second line, no
 *           legend) when `benchmark_curve` is `[]` or absent; the
 *           detail view doesn't overflow at a 375px mobile viewport.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

/** @param {import('@playwright/test').Page} page */
async function openSessionsTab(page) {
  await page.goto('/admin/execution?tab=sessions', { waitUntil: 'domcontentloaded' });
}

function sessionsTable(page) {
  return page.locator('.sl-table').first();
}

/** Locate the data row whose owner column contains `owner`. */
function rowForOwner(page, owner) {
  return page.locator('.sl-row:not(.sl-row-head)', { hasText: owner });
}

const FIXTURE = {
  sessions: [
    {
      id: 401,
      mode: 'sim',
      owner: 'alice',
      started_at: '2026-12-05T09:00:00+05:30',
      ended_at: '2026-12-05T10:00:00+05:30',
      end_reason: 'released',
      order_count: 6,
      event_count: 40,
      has_start_params: true,
      summary: {
        total_pnl_remaining: 12500,
        total_fees: 320.5,
        net_pnl_remaining: 12179.5,
        hung_positions: 0,
        regime: 'bull',
        win_count: 4,
        loss_count: 1,
        scratch_count: 0,
        max_drawdown: 3200,
        equity_curve: [[0, 0], [5, 2000], [10, -1200], [20, 5000], [30, 12500]],
        benchmark_curve: [[0, 0], [5, 1000], [10, 500], [20, 1500], [30, 1800]],
      },
    },
    {
      id: 402,
      mode: 'sim',
      owner: 'bob',
      started_at: '2026-12-05T09:00:00+05:30',
      ended_at: '2026-12-05T10:00:00+05:30',
      end_reason: 'released',
      order_count: 0,
      event_count: 2,
      has_start_params: true,
      summary: {
        total_pnl_remaining: 500,
        total_fees: 10,
        net_pnl_remaining: 490,
        hung_positions: 0,
        regime: null,
        win_count: 1,
        loss_count: 0,
        scratch_count: 0,
        max_drawdown: 0,
        equity_curve: [[0, 0], [1, 500]],
        // No involved symbols this run (e.g. a seeded book with no
        // agent fills) — the documented `[]` degrade.
        benchmark_curve: [],
      },
    },
    {
      id: 403,
      mode: 'replay',
      owner: 'carol',
      started_at: '2026-12-05T09:00:00+05:30',
      ended_at: '2026-12-05T10:00:00+05:30',
      end_reason: 'released',
      order_count: 0,
      event_count: 2,
      has_start_params: true,
      summary: {
        total_pnl_remaining: 0,
        total_fees: 0,
        net_pnl_remaining: 0,
        hung_positions: 0,
        regime: null,
        win_count: 0,
        loss_count: 0,
        scratch_count: 0,
        max_drawdown: 0,
        equity_curve: [[0, 0]],
        // Pre-Sprint-30-shaped summary — key absent entirely.
      },
    },
  ],
};

test.describe('Sessions list — buy-and-hold benchmark overlay (Sprint 30)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await page.route('**/api/admin/execution/sessions*', (route) => {
      if (route.request().method() !== 'GET') return route.fallback();
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(FIXTURE),
      });
    });
  });

  test('a session with both curves populated shows two visually distinct lines and a legend', async ({ page }) => {
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    await rowForOwner(page, 'alice').locator('.sl-expand-btn').click();
    const detail = page.locator('.sl-detail');
    await expect(detail).toBeVisible();

    const strategyLine = detail.locator('path.data-path');
    const benchmarkLine = detail.locator('path.eq-benchmark-path');
    await expect(strategyLine).toHaveCount(2); // filled area + line, both carry `.data-path`
    await expect(benchmarkLine).toHaveCount(1);

    // Distinct stroke colour/dash — never the same rendered line twice.
    await expect(benchmarkLine).toHaveAttribute('stroke-dasharray', '6 3');
    const strokeColor = await benchmarkLine.getAttribute('stroke');
    expect(strokeColor).not.toBe('#fbbf24');

    // Legend names both series.
    const legend = detail.locator('.eq-legend');
    await expect(legend).toBeVisible();
    await expect(legend).toContainText('Strategy');
    await expect(legend).toContainText('Buy & Hold');
  });

  test('a session with benchmark_curve == [] shows only the strategy line, no legend, no broken overlay', async ({ page }) => {
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    await rowForOwner(page, 'bob').locator('.sl-expand-btn').click();
    const detail = page.locator('.sl-detail');
    await expect(detail).toBeVisible();

    await expect(detail.locator('.eq-svg')).toBeVisible();
    await expect(detail.locator('path.eq-benchmark-path')).toHaveCount(0);
    await expect(detail.locator('.eq-legend')).toHaveCount(0);
  });

  test('a session with no `benchmark_curve` key at all (pre-Sprint-30 shape) renders exactly like the empty-array case', async ({ page }) => {
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    await rowForOwner(page, 'carol').locator('.sl-expand-btn').click();
    const detail = page.locator('.sl-detail');
    await expect(detail).toBeVisible();

    await expect(detail.locator('.eq-svg')).toBeVisible();
    await expect(detail.locator('path.eq-benchmark-path')).toHaveCount(0);
    await expect(detail.locator('.eq-legend')).toHaveCount(0);
  });

  test('mobile viewport (375px) — the benchmark legend does not overflow', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    await rowForOwner(page, 'alice').locator('.sl-expand-btn').click();
    await expect(page.locator('.eq-legend')).toBeVisible();

    const overflowX = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
    expect(overflowX).toBeLessThanOrEqual(2);
  });
});
