/**
 * LIVE-ONLY (excluded from the gate). Moved from exchange_registry_frontend_switch.spec.js:
 * the test reads the admin settings page's override checkboxes, which are built from
 * the operator's live settings store, so it needs the real admin API. The static
 * registry checks (generated exchanges.json import, fallback gate exchanges) stay in
 * the gated spec. The old PLAYWRIGHT_RUN_ADMIN_SETTINGS env gate is removed: the live
 * config is the explicit opt-in.
 *
 * Run: cd frontend && npm run test:e2e:live -- e2e/exchange_registry_frontend_switch.live.spec.js
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.describe('admin settings — schedule gate exchanges on the live settings page', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  test('Add Override lists the exchanges of the live NON-MCX default row (#144)', async ({ page }) => {
    await loginAsAdmin(page);
    await page.goto('/admin/settings', { waitUntil: 'domcontentloaded', timeout: 30_000 });
    const addBtn = page.getByRole('button', { name: /\+ Add Override/i }).first();
    await expect(addBtn).toBeVisible({ timeout: 15_000 });
    await addBtn.click();
    const checkboxes = page.locator('label:has(input[type="checkbox"]) span.font-mono');
    await expect(checkboxes.first()).toBeVisible({ timeout: 10_000 });
    const exchanges = (await checkboxes.allTextContents()).map((t) => t.trim());
    // Default gate is the first default row's (NON-MCX): its own exchanges.
    expect(exchanges).toEqual(expect.arrayContaining(['NSE', 'BSE', 'NFO', 'BFO', 'CDS']));
  });
});
