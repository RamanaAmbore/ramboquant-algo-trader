// Verify chart axis text + grid lines render at the bumped styling across
// Dashboard (equity curve) and Derivatives (payoff chart).
//
// Mocked: the book, derivatives and dashboard-chart feeds are fixtures, so the
// assertions hold on the dev host without live market data or a real login.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';
import { mockDashboardCharts } from './fixtures/dashboardChartsMock.js';

test.beforeEach(async ({ page }) => {
  await mockPulseEnv(page);
  await mockDerivativesApi(page);
  await mockDashboardCharts(page);
  await loginAsAdmin(page);
  await page.setViewportSize({ width: 1440, height: 1200 });
});

test('dashboard equity curve axis text and dashed grid are legible', async ({ page }) => {
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  // The equity curve lives in the Intraday tab; NAV is the default and all tabs stay mounted.
  await page.getByText('Intraday', { exact: true }).first().click();

  // Find the inline equity-curve SVG.
  const eqSvg = page.locator('svg.eq-svg').first();
  await expect(eqSvg).toBeVisible({ timeout: 20_000 });

  // At least one axis label is at the bumped font-size (11; older styling was 9/10).
  const axisLabels = eqSvg.locator('text');
  await expect(axisLabels.first()).toBeAttached({ timeout: 10_000 });
  const fontSizes = await axisLabels.evaluateAll(
    (els) => els.map((e) => e.getAttribute('font-size')).filter(Boolean),
  );
  expect(fontSizes, 'equity axis labels must include the bumped 11px size').toContain('11');

  // At least 4 vertical x-grid lines are drawn; their dash comes from app.css
  // (.chart-grid-line-minor, stroke-dasharray), not a markup attribute.
  const minorGrid = eqSvg.locator('line.chart-grid-line-minor');
  await expect(minorGrid.first()).toBeAttached({ timeout: 10_000 });
  expect(await minorGrid.count(), 'at least 4 vertical x-grid lines').toBeGreaterThanOrEqual(4);
  const dash = await minorGrid.first().evaluate((el) => getComputedStyle(el).strokeDasharray);
  expect(dash, 'vertical grid lines must be dashed').not.toBe('none');
});

test('derivatives payoff chart renders legible axis labels', async ({ page }) => {
  await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });

  // The payoff SVG renders once the mocked strategy resolves.
  const payoff = page.locator('svg.payoff-svg').first();
  await expect(payoff).toBeVisible({ timeout: 20_000 });

  // Milestone and axis labels draw at 10 or 11 px (OptionsPayoff.svelte).
  await expect(payoff.locator('text').first()).toBeAttached({ timeout: 10_000 });
  const payoffSizes = await payoff.locator('text').evaluateAll(
    (els) => els.map((e) => e.getAttribute('font-size')).filter(Boolean),
  );
  expect(payoffSizes.some((sz) => sz === '10' || sz === '11'), 'payoff labels draw at 10 or 11px').toBe(true);
});
