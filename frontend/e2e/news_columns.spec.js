// Verify the activity News tab flows its headlines into 2 columns on wide
// desktop and collapses to 1 column at or below 900px.
//
// The dashboard's News card was retired: the activity card's default tab is
// News, served by LogPanel → NewsList with `columns={2}`. NewsList's own CSS
// drops `column-count` to 1 under 900px. Both projects run this one test; the
// expected count is derived from the project's own viewport width, so no
// project skips.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockDashboardCharts } from './fixtures/dashboardChartsMock.js';

const HEADLINES = Array.from({ length: 8 }, (_, i) => ({
  title: `Market headline ${i + 1}`,
  link: `https://example.com/news/${i + 1}`,
  source: 'Example Wire',
  timestamp: new Date(Date.UTC(2026, 11, 22, 3, i, 0)).toISOString(),
}));

test.describe('activity News tab column flow', () => {
  test('headlines flow into 2 columns on desktop and 1 column at or below 900px', async ({ page }) => {
    await mockPulseEnv(page);
    await mockDashboardCharts(page);
    await page.route(/\/api\/news\/?(\?.*)?$/, (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ items: HEADLINES, refreshed_at: '2026-12-22T03:30:00Z' }),
    }));
    await loginAsAdmin(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    const list = page.locator('.log-news-panel .newslist');
    await expect(list.locator('li')).toHaveCount(HEADLINES.length, { timeout: 30_000 });

    const width = page.viewportSize()?.width ?? 0;
    const expected = width > 900 ? 2 : 1;
    const colCount = await list.evaluate((el) => parseInt(getComputedStyle(el).columnCount, 10) || 0);
    expect(colCount).toBe(expected);
  });
});
