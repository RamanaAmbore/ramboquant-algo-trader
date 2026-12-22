/**
 * LIVE-ONLY (excluded from the gate). Moved from chart_crosshair_consistency.spec.js:
 * PriceChart, MultiPriceChart and the execution-page EquityCurve render only after a
 * real simulator run produces price and P&L history. The simulator is dev-only, so
 * these cases cannot run behind the dead API proxy. Run: npm run test:e2e:live
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(90_000);
const TIMEOUT = 60_000;

/** Sweep the pointer across the SVG plot area until a crosshair line appears. */
async function sweepHover(page, svg) {
  const box = await svg.boundingBox();
  if (!box) return null;
  for (const frac of [0.5, 0.35, 0.65, 0.25, 0.75]) {
    await page.mouse.move(box.x + box.width * frac, box.y + box.height * 0.5);
    const line = svg.locator('g.chart-crosshair line').first();
    await line.waitFor({ state: 'attached', timeout: 500 }).catch(() => {});
    if (await line.count()) return line;
  }
  return null;
}

test('crosshair consistency: PriceChart renders the canonical vertical crosshair (no dot)', async ({ page }) => {
  await loginAsAdmin(page);
  await page.goto('/admin/execution', { waitUntil: 'domcontentloaded', timeout: TIMEOUT });

  const svg = page.locator('svg.chart-svg').first();
  const appeared = await svg.waitFor({ state: 'visible', timeout: TIMEOUT }).then(() => true).catch(() => false);
  expect(appeared, 'PriceChart not rendered — needs open sim/paper orders with price history').toBe(true);

  const line = await sweepHover(page, svg);
  expect(line, 'No hover-crosshair appeared — PriceChart has no price history to hover').toBeTruthy();

  await expectCanonicalCrosshairStyle(line);
  // PriceChart passes showDot={false} — see its source comment.
  await expect(svg.locator('g.chart-crosshair circle')).toHaveCount(0);
});

test('crosshair consistency: MultiPriceChart renders the canonical vertical crosshair (no dot)', async ({ page }) => {
  await loginAsAdmin(page);
  await page.goto('/admin/execution', { waitUntil: 'domcontentloaded', timeout: TIMEOUT });

  const svg = page.locator('svg.mpc-svg').first();
  const appeared = await svg.waitFor({ state: 'visible', timeout: TIMEOUT }).then(() => true).catch(() => false);
  expect(appeared, 'MultiPriceChart not rendered — needs a simulator run with leg series').toBe(true);

  const line = await sweepHover(page, svg);
  expect(line, 'No hover-crosshair appeared — MultiPriceChart has no series data').toBeTruthy();

  await expectCanonicalCrosshairStyle(line);
  // MultiPriceChart passes showDot={false} — multi-series, no single y at pointer.
  await expect(svg.locator('g.chart-crosshair circle')).toHaveCount(0);
});

test('crosshair consistency: EquityCurve renders the canonical crosshair with its P&L dot', async ({ page }) => {
  await loginAsAdmin(page);
  await page.goto('/admin/execution', { waitUntil: 'domcontentloaded', timeout: TIMEOUT });

  const svg = page.locator('svg.eq-svg').first();
  const appeared = await svg.waitFor({ state: 'visible', timeout: TIMEOUT }).then(() => true).catch(() => false);
  expect(appeared, 'EquityCurve not rendered — needs a simulator run with P&L ticks').toBe(true);

  const line = await sweepHover(page, svg);
  expect(line, 'No hover-crosshair appeared — EquityCurve has no P&L ticks to hover').toBeTruthy();

  await expectCanonicalCrosshairStyle(line);
  // EquityCurve keeps its dot (showDot default), P&L-signed via dotColor.
  await expect(svg.locator('g.chart-crosshair circle')).toHaveCount(1);
});
