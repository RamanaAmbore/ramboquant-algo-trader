/**
 * Chart times are IST whatever the viewer's zone (issue 193). The browser runs
 * in New York; every axis label and tooltip must still show the IST wall clock.
 */
import { test, expect } from '@playwright/test';
import { mockChartPageEnv } from './fixtures/chartPageEnv.js';

test.use({ timezoneId: 'America/New_York' });
test.setTimeout(90_000);

const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
const axisTexts = (scope) => scope.locator('svg text').allTextContents();

async function hoverMiddle(page, svg) {
  await svg.scrollIntoViewIfNeeded();
  const b = await svg.boundingBox();
  await page.mouse.move(b.x + b.width * 0.5, b.y + b.height * 0.5);
  await page.mouse.move(b.x + b.width * 0.5 + 1, b.y + b.height * 0.5);
}

test('price, equity and multi-price charts label UTC instants in IST', async ({ page }) => {
  await page.goto('/ui-primitives', { waitUntil: 'domcontentloaded' });
  const demo = page.getByTestId('chart-series-demo');
  // 60 one-minute ticks from 03:00Z = 08:30 IST (New York would read 22:00).
  await expect.poll(async () => (await axisTexts(demo)).filter((t) => t === '08:30:00').length).toBe(2);
  expect(await axisTexts(demo)).toContain('09:29:00');
  await expect.poll(async () => (await page.locator('.price-chart svg text').allTextContents())).toContain('09:15:00');

  for (const svg of [demo.locator('svg').filter({ hasText: '08:30:00' }).first(),
    demo.locator('svg').filter({ hasText: '08:30:00' }).nth(1)]) {
    await hoverMiddle(page, svg);
    await expect(page.locator('.chart-tooltip-ts').first()).toHaveText(/^0[89]:\d\d:00$/);
    await page.mouse.move(0, 0);
  }
});

test('intraday tick and 1D bar tooltips show IST, including the IST calendar day', async ({ page }) => {
  await mockChartPageEnv(page);
  const ticks = Array.from({ length: 60 }, (_, i) => ({
    ts: new Date(Date.UTC(2026, 11, 18, 4, i)).toISOString(), ltp: 100 + Math.sin(i / 5) * 3, bid: 99, ask: 104,
  }));
  await page.route('**/api/charts/price-history**', (r) => r.fulfill(json({ ticks, events: [], kind: 'underlying' })));
  // 20:00Z onwards on the 17th is 01:30 IST on the 18th (15:00 on the 17th in New York).
  const bars = Array.from({ length: 12 }, (_, i) => ({
    ts: new Date(Date.UTC(2026, 11, 17, 20, i * 5)).toISOString(), open: 100, high: 101, low: 99, close: 100, volume: 10,
  }));
  await page.route('**/api/options/historical**', (r) => r.fulfill(json({
    symbol: 'NIFTY 50', instrument_token: 1, interval: '5minute', bars, partial: false,
  })));
  await page.goto(`/charts?symbol=${encodeURIComponent('NIFTY 50')}&mode=live`, { waitUntil: 'domcontentloaded' });
  const svg = page.locator('svg.cw-svg');
  await expect(svg).toBeVisible({ timeout: 45_000 });
  await page.getByRole('button', { name: '1D', exact: true }).first().click();
  await expect.poll(async () => (await svg.locator('text').allTextContents())).toContain('01:30');
  await hoverMiddle(page, svg);
  await expect(page.locator('.chart-tooltip-ts').first()).toHaveText(/^18 Dec 2026 0[12]:\d\d$/);

  await page.getByRole('button', { name: /^Intra/ }).first().click();
  const tick = page.locator('svg.cw-intraday-svg');
  await expect(tick).toBeVisible({ timeout: 30_000 });
  await hoverMiddle(page, tick);
  await expect(page.locator('.chart-tooltip-ts').last()).toHaveText(/^(09|10):\d\d:00 IST$/);
});
