/**
 * grid_search_button_toggle.spec.js
 *
 * GridSearchButton: a second click on the search button must close the
 * (empty) inline filter. Before the fix the mousedown blurred the empty
 * input, the blur handler collapsed it, and the click that followed
 * re-opened it, so only Escape could close it.
 *
 * Mounted on /activity (LogPanel header) with the order feed mocked; no
 * live API is used.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockTwoAccountOrders } from './fixtures/activityAccountsMock.js';

test.describe('GridSearchButton toggle', () => {
  test.setTimeout(60_000);

  test('second click on the search button closes the empty input', async ({ page }) => {
    await loginAsAdmin(page);
    await mockTwoAccountOrders(page);
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });

    const btn = page.locator('.lp-header-wrap button.grid-search-btn').first();
    const input = page.locator('.lp-header-wrap input.grid-search-input');
    await expect(btn).toBeVisible({ timeout: 20_000 });

    await btn.click();
    await expect(input, 'first click opens and focuses the input').toBeFocused();
    await btn.click();
    await expect(input, 'second click closes it').toHaveCount(0);
    await expect(btn).toHaveAttribute('aria-pressed', 'false');
  });

  test('a typed filter stays open on blur; the button then clears and closes it', async ({ page }) => {
    await loginAsAdmin(page);
    await mockTwoAccountOrders(page);
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });

    const btn = page.locator('.lp-header-wrap button.grid-search-btn').first();
    const input = page.locator('.lp-header-wrap input.grid-search-input');
    await expect(btn).toBeVisible({ timeout: 20_000 });

    await btn.click();
    await input.fill('abc');
    await page.locator('body').click({ position: { x: 5, y: 300 } });
    await expect(input, 'non-empty filter stays open after blur').toBeVisible();
    await btn.click();
    await expect(input).toHaveCount(0);
  });
});
