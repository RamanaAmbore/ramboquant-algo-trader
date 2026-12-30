/**
 * strategy_detail_metrics_infohint.spec.js
 *
 * /strategies/[id]'s "Risk-adjusted metrics" grid (Sharpe, Sortino,
 * Max DD, Max DD %, Win rate, Daily avg, Daily vol, Cumulative) used
 * plain `title=` attributes on each `.metric-lbl` with no InfoHint
 * import at all. Fix: each label now carries an `<InfoHint popup>`
 * chip with the same wording the `title=` attribute used to carry —
 * same house pattern as ChartWorkspace.svelte's Greeks strip and
 * OptionsPayoff.svelte's stat overlay (sibling fix, same batch).
 *
 * Five quality dimensions:
 *  1. SSOT    — n/a (display-only copy).
 *  2. Perf    — n/a.
 *  3. Stale   — no `.metric-lbl` carries a `title=` attribute any
 *               more (would show a second, native tooltip stacked on
 *               the new InfoHint popover).
 *  4. Reuse   — exercises the shared InfoHint open/close +
 *               `[role="tooltip"]` contract.
 *  5. UX      — all 8 metrics get a chip, not a partial subset.
 *
 * Rendered against mocked strategy endpoints (dead API proxy).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const METRIC_LABELS = ['Sharpe', 'Sortino', 'Max DD', 'Max DD %', 'Win rate', 'Daily avg', 'Daily vol', 'Cumulative'];
const STRATEGY_ID = 7;

test.describe('/strategies/[id] — Risk-adjusted metrics labels get InfoHint chips', () => {
  test('all 8 metric labels carry a clickable InfoHint chip, none left on a bare title=', async ({ page }) => {
    const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    const strategy = {
      id: STRATEGY_ID, name: 'Mock strategy', description: '', active: true,
      mode: 'paper', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-22T00:00:00Z',
    };
    const metrics = {
      days: 90, n_samples: 30, sharpe: 1.23, sortino: 1.5, max_drawdown: 1200,
      max_drawdown_pct: 0.05, win_rate: 0.6, mean_daily_pnl: 120, daily_vol: 800, cumulative_pnl: 3600,
    };
    await page.route(`**/api/strategies/${STRATEGY_ID}/metrics**`, (route) => route.fulfill(json(metrics)));
    await page.route(`**/api/strategies/${STRATEGY_ID}/snapshots**`, (route) => route.fulfill(json([])));
    await page.route(`**/api/strategies/${STRATEGY_ID}/lots**`, (route) => route.fulfill(json([])));
    await page.route(`**/api/strategies/${STRATEGY_ID}`, (route) => route.fulfill(json(strategy)));
    await page.route('**/api/strategies/', (route) => route.fulfill(json([strategy])));

    await loginAsAdmin(page);
    await page.goto(`/strategies/${STRATEGY_ID}`, { waitUntil: 'domcontentloaded' });

    const metricsGrid = page.locator('.strat-metrics-grid');
    await expect(metricsGrid, 'metrics grid must render from the mocked metrics payload').toBeVisible({ timeout: 15_000 });

    // Stale check first — no leftover title= on any metric label.
    await expect(page.locator('.metric-lbl[title]')).toHaveCount(0);

    for (const label of METRIC_LABELS) {
      const metricLbl = page.locator('.metric-lbl', { has: page.locator('.metric-lbl-txt', { hasText: label }) }).first();
      await expect(metricLbl).toBeVisible();
      const infoBtn = metricLbl.locator('button.info-btn');
      await expect(infoBtn).toHaveCount(1);
    }

    // Spot-check one chip's full open/close + wording contract.
    const sharpeLbl = page.locator('.metric-lbl', { has: page.locator('.metric-lbl-txt', { hasText: 'Sharpe' }) }).first();
    const sharpeBtn = sharpeLbl.locator('button.info-btn');
    await sharpeBtn.click();
    const popover = page.locator('[role="tooltip"]').first();
    await expect(popover).toBeVisible();
    await expect(popover).toContainText('Annualised Sharpe ratio');
    await sharpeBtn.click();
    await expect(page.locator('[role="tooltip"]')).toHaveCount(0);
  });
});

// #30: section titles are shared CardHeaders (no hand-rolled h2.section-heading, no divider bar).
test('/strategies/[id] — Risk-adjusted metrics and P&L curve titles render through CardHeader', async ({ page }) => {
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  const id = 7;
  const strategy = { id, name: 'Mock strategy', description: '', active: true, mode: 'paper',
    created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-22T00:00:00Z' };
  const metrics = { days: 90, n_samples: 30, sharpe: 1.2, sortino: 1.5, max_drawdown: 1, max_drawdown_pct: 0.05,
    win_rate: 0.6, mean_daily_pnl: 1, daily_vol: 1, cumulative_pnl: 1 };
  await page.route(`**/api/strategies/${id}/metrics**`, (r) => r.fulfill(json(metrics)));
  await page.route(`**/api/strategies/${id}/snapshots**`, (r) => r.fulfill(json([])));
  await page.route(`**/api/strategies/${id}/lots**`, (r) => r.fulfill(json([])));
  await page.route(`**/api/strategies/${id}`, (r) => r.fulfill(json(strategy)));
  await page.route('**/api/strategies/', (r) => r.fulfill(json([strategy])));
  await loginAsAdmin(page);
  await page.goto(`/strategies/${id}`, { waitUntil: 'domcontentloaded' });
  const m = page.locator('.strat-detail-metrics .card-header');
  await expect(m.locator('.ch-title')).toHaveText('Risk-adjusted metrics');
  await m.locator('.strat-metrics-meta .info-btn').click();
  await expect(page.locator('.info-popout')).toContainText('30 daily deltas');
  await expect(page.locator('.strat-detail-snapshot .card-header .ch-title')).toHaveText('P&L curve');
  await expect(page.locator('.strat-detail-metrics .ch-sep, .strat-detail-snapshot .ch-sep')).toHaveCount(0);
  await expect(page.locator('.strat-detail-metrics h2.section-heading, .strat-detail-snapshot h2.section-heading')).toHaveCount(0);
});
