/**
 * Test: open SymbolPanel from a pulse row (Place order context menu)
 * → click chart icon inside SymbolPanel header
 * → ChartModal opens
 * → click X → must close.
 *
 * Hermetic: loginAsAdmin + mockOrderModalEnv (book, ticket envelope, accounts,
 * NFO instrument master) + mockChartApis (chart history). Relative URLs only,
 * so the run uses the local webServer or PLAYWRIGHT_BASE_URL.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockOrderModalEnv } from './fixtures/groupA_orderModal.js';
import { mockChartApis } from './fixtures/chartMocks.js';

const TIMEOUT = 30_000;

test.describe('SymbolPanel chart icon opens and closes ChartModal', () => {
  test.setTimeout(90_000);

  test('SymbolPanel → chart icon → ChartModal X close', async ({ page }) => {
    await loginAsAdmin(page);
    await mockOrderModalEnv(page);
    await mockChartApis(page);

    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const niftyRow = page.locator('.ag-row').filter({ hasText: 'NIFTY' }).first();
    await expect(niftyRow).toBeVisible({ timeout: TIMEOUT });

    // Open the row's context menu (sym-actions is revealed on hover, so the
    // click is dispatched directly, as the other pulse specs do). The menu can
    // miss the first dispatch while the grid is still settling, so the open is
    // retried until the Place order item is visible.
    const placeOrder = page.locator('button.ctx-item', { hasText: 'Place order' }).first();
    await expect(async () => {
      await niftyRow.locator('.sym-actions').first().evaluate((el) => {
        el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
      });
      await expect(placeOrder).toBeVisible({ timeout: 2_000 });
    }).toPass({ timeout: TIMEOUT });
    await placeOrder.click();

    const symPanel = page.locator('.oes-overlay');
    await expect(symPanel).toHaveCount(1, { timeout: TIMEOUT });

    const chartIcon = page.locator('.oes-chart-btn').first();
    await expect(chartIcon).toBeVisible({ timeout: TIMEOUT });
    await chartIcon.click({ force: true });

    const chartModal = page.locator('.cm-overlay');
    await expect(chartModal).toHaveCount(1, { timeout: TIMEOUT });
    await expect(chartModal.locator('.cm-close').first()).toBeVisible({ timeout: TIMEOUT });

    await chartModal.locator('.cm-close').first().click();
    await expect(chartModal).toHaveCount(0, { timeout: TIMEOUT });
  });
});
