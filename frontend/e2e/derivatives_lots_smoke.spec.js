/**
 * derivatives_lots_smoke.spec.js (mocked)
 *
 * The /admin/derivatives page loads without an error banner after the
 * instruments IndexedDB cache is cleared and the page reloads. The instrument
 * master is mocked, so this runs behind the dead-proxy gate. The real MCX
 * lot-size payload is asserted in derivatives_lots_smoke.live.spec.js.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

/** Clear the 'ramboq' IndexedDB so the next load refetches the instrument master. */
async function clearInstrumentsIDB(page) {
  await page.evaluate(() => new Promise((resolve, reject) => {
    const req = indexedDB.deleteDatabase('ramboq');
    req.onsuccess = () => resolve();
    req.onerror = () => reject(req.error);
    req.onblocked = () => resolve();
  }));
}

test.describe('Derivatives page after an instruments cache clear', () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test('5-UX: /admin/derivatives loads without error after IDB clear', async ({ page }) => {
    await loginAsAdmin(page);
    await mockDerivativesApi(page);
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#opt-und')).toBeVisible({ timeout: 20_000 });
    await clearInstrumentsIDB(page);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#opt-und')).toBeVisible({ timeout: 20_000 });

    const errorBanner = page.locator('[class*="error-banner"], .api-error, [data-testid="error"]');
    await expect(errorBanner, 'no error banner after IDB clear + reload').toHaveCount(0);
    const heading = page.locator('h1, .algo-title-group, [class*="page-title"]').first();
    await expect(heading).toBeVisible({ timeout: 10_000 });
  });
});
