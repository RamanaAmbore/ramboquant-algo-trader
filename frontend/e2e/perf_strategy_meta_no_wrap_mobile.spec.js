// @ts-check
// PerformancePage strategy strip: the two explanatory clauses (margin use,
// live updates) sit behind an InfoHint, so the strip takes one short line on a
// phone with no clause wrapping and no horizontal scroll.

import { test, expect } from '@playwright/test';

test.describe('PerformancePage — strategy strip carries no static help text', () => {
  test('mobile 375px — clauses are in the InfoHint, strip fits', async ({ page }) => {
    await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto('/performance', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.perf-strategy');
    await strip.waitFor({ timeout: 20_000 });

    await expect(page.locator('.perf-strategy-meta')).toHaveCount(0);
    await expect(strip).not.toContainText('stock-backed margin');
    await expect(strip).not.toContainText('positions update live');
    const fit = await strip.evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(fit).toBeLessThanOrEqual(1);

    await strip.locator('.info-btn').click();
    const pop = page.locator('.info-popout');
    await expect(pop).toContainText('stock-backed margin fund covered calls');
    await expect(pop).toContainText('Positions update live during market hours');
  });
});
