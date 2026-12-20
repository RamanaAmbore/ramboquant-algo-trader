/**
 * execution_sessions_equity_curve.spec.js
 *
 * Sprint 29 (frontend half) — SessionsList.svelte's new expandable
 * detail view: a completed sim/replay session's `summary.equity_curve`
 * ([tick_index, value] pairs — see backend/api/algo/
 * mode_session_summary.py) rendered via EquityCurve.svelte's new
 * `points` prop, alongside win/loss/drawdown/fee stats already present
 * on `summary`.
 *
 * Mocks GET /api/admin/execution/sessions directly (same convention
 * execution_sessions_list.spec.js already established for this
 * endpoint) — no real running sim/replay session needed.
 *
 * Five quality dimensions:
 *  SSOT   — one mocked /sessions response drives the expand affordance,
 *           the rendered stats, and the chart; EquityCurve's own
 *           `points` branch is the SAME component the Sandbox
 *           simulator's live equity curve already uses (see the
 *           dedicated regression check at the bottom of this file).
 *  Perf   — route mock only; no real sim/replay driver spun up.
 *  Stale  — n/a (new surface, no superseded code path).
 *  Reuse  — same loginAsAdmin + page.route mock convention as
 *           execution_sessions_list.spec.js; same EquityCurve
 *           component the Sandbox simulator already renders from.
 *  UX     — a `summary == null` row shows no expand affordance (never
 *           a broken/empty chart); a `summary.equity_curve == []` row
 *           shows an explicit "no tick data" empty state, never a
 *           blank SVG; the detail view doesn't overflow at a 375px
 *           mobile viewport.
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
      id: 301,
      mode: 'sim',
      owner: 'alice',
      started_at: '2026-12-01T09:00:00+05:30',
      ended_at: '2026-12-01T10:00:00+05:30',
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
      },
    },
    {
      id: 302,
      mode: 'replay',
      owner: 'bob',
      started_at: '2026-12-02T09:00:00+05:30',
      ended_at: null, // still running — contract says summary is null here
      end_reason: null,
      order_count: 0,
      event_count: 0,
      has_start_params: true,
      summary: null,
    },
    {
      id: 303,
      mode: 'sim',
      owner: 'carol',
      started_at: '2026-12-03T09:00:00+05:30',
      ended_at: '2026-12-03T09:05:00+05:30',
      end_reason: 'no ticks before stop',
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
        equity_curve: [],
      },
    },
    {
      id: 304,
      mode: 'paper',
      owner: 'dave',
      started_at: '2026-12-04T09:00:00+05:30',
      ended_at: '2026-12-04T10:00:00+05:30',
      end_reason: null,
      order_count: 2,
      event_count: 5,
      has_start_params: false,
      // No `summary` key at all — mirrors a pre-Sprint-27 row / paper's
      // own "never computes one" case.
    },
  ],
};

test.describe('Sessions list — equity curve detail (Sprint 29)', () => {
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

  test('a completed session with a populated equity_curve expands to show the chart and key stats', async ({ page }) => {
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    const row = rowForOwner(page, 'alice');
    const expandBtn = row.locator('.sl-expand-btn');
    await expect(expandBtn).toBeVisible();
    await expect(expandBtn).toHaveAttribute('aria-expanded', 'false');

    await expandBtn.click();
    await expect(expandBtn).toHaveAttribute('aria-expanded', 'true');

    const detail = page.locator('.sl-detail');
    await expect(detail).toBeVisible();

    // Key stats from `summary` render (aggFmt's own decimal rule rounds
    // |v| >= 100 to 0 decimals — net_pnl_remaining 12179.5 -> "12,180",
    // total_fees 320.5 -> "321").
    await expect(detail).toContainText('₹12,180'); // net P&L
    await expect(detail).toContainText('4 / 1 / 0'); // win / loss / scratch
    await expect(detail).toContainText('-₹3,200'); // max drawdown magnitude (moneyFmt: minus before the symbol)
    await expect(detail).toContainText('₹321'); // fees

    // The chart itself rendered (not the empty state).
    await expect(detail.locator('.eq-svg')).toBeVisible();
    await expect(detail.locator('.eq-empty')).toHaveCount(0);

    // Clicking again collapses it.
    await expandBtn.click();
    await expect(page.locator('.sl-detail')).toHaveCount(0);
  });

  test('a session with summary == null (still running) shows no broken chart and no expand affordance', async ({ page }) => {
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    const row = rowForOwner(page, 'bob');
    await expect(row.locator('.sl-expand-btn')).toHaveCount(0);
    await expect(row.locator('.sl-expand-none')).toBeVisible();

    // No way to ever reach a chart for this row.
    await expect(page.locator('.sl-detail')).toHaveCount(0);
  });

  test('a row with no `summary` key at all (paper / pre-Sprint-27) also shows no expand affordance', async ({ page }) => {
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    const row = rowForOwner(page, 'dave');
    await expect(row.locator('.sl-expand-btn')).toHaveCount(0);
    await expect(row.locator('.sl-expand-none')).toBeVisible();
  });

  test('a session with summary.equity_curve == [] shows a "no tick data" empty state, never a blank SVG', async ({ page }) => {
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    const row = rowForOwner(page, 'carol');
    await row.locator('.sl-expand-btn').click();

    const detail = page.locator('.sl-detail');
    await expect(detail).toBeVisible();
    await expect(detail.locator('.eq-empty')).toContainText('No tick data recorded for this session.');
    await expect(detail.locator('.eq-svg')).toHaveCount(0);

    // Stats still render even with an empty curve (all-zero summary).
    await expect(detail).toContainText('0 / 0 / 0');
  });

  test('only one row is expanded at a time (accordion)', async ({ page }) => {
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    await rowForOwner(page, 'alice').locator('.sl-expand-btn').click();
    await expect(page.locator('.sl-detail')).toHaveCount(1);

    await rowForOwner(page, 'carol').locator('.sl-expand-btn').click();
    await expect(page.locator('.sl-detail')).toHaveCount(1);
    // The alice detail is gone; only carol's (empty-state) remains.
    await expect(page.locator('.sl-detail').first()).toContainText('No tick data recorded');
  });

  test('mobile viewport (375px) — the expanded detail view does not overflow', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await openSessionsTab(page);
    const table = sessionsTable(page);
    await table.waitFor({ state: 'visible', timeout: 15_000 });

    await rowForOwner(page, 'alice').locator('.sl-expand-btn').click();
    await expect(page.locator('.sl-detail')).toBeVisible();

    const overflowX = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
    // A small tolerance for sub-pixel rounding; a real layout overflow
    // would be many pixels, not a rounding artifact.
    expect(overflowX).toBeLessThanOrEqual(2);
  });
});

test.describe('Sandbox simulator — live EquityCurve (ticks path) regression check', () => {
  test('SimulatorPanel still renders its live, ticks-based equity curve unaffected by the new points prop', async ({ page }) => {
    await loginAsAdmin(page);
    await page.goto('/admin/execution?tab=sim', { waitUntil: 'domcontentloaded' });

    // SimulatorPanel only mounts <EquityCurve> inside `{#if positions.
    // length}` (a real scenario with at least one leg needs to be
    // running) — same precondition chart_crosshair_consistency.spec.js
    // already documents for this exact component
    // ("EquityCurve not rendered — needs a simulator run with P&L
    // ticks"). This is a dev-environment limitation, not something
    // this spec can fix, so it follows that file's own skip
    // convention rather than asserting hard visibility.
    const eqShell = page.locator('.eq-shell').first();
    const appeared = await eqShell.waitFor({ state: 'visible', timeout: 15_000 })
      .then(() => true).catch(() => false);
    if (!appeared) {
      test.skip(true, 'EquityCurve not rendered — needs a simulator run with positions');
      return;
    }

    // If it DID render, it must be the live ticks-based copy, never
    // the new points-mode empty-state text — that would indicate the
    // two rendering paths got crossed.
    await expect(eqShell).not.toContainText('No tick data recorded for this session.');
  });
});
