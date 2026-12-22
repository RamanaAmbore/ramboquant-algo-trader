/**
 * ui_polish_round4_smoke.spec.js
 *
 * Playwright smoke test for UI Polish Round 4 changes.
 *
 * Tests cover:
 * - Signals button visible border on charts
 *
 * Rendered against mocked chart feeds and app-shell state (dead API proxy).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockChartApis, mockChartShell } from './fixtures/chartMocks.js';

test.describe('UI Polish Round 4 smoke tests', () => {
  test('signals button visible border', async ({ page }) => {
    test.setTimeout(60_000);

    await mockChartApis(page);
    await mockChartShell(page);
    await loginAsAdmin(page);
    await page.goto('/charts?symbol=NIFTY+50', { waitUntil: 'domcontentloaded' });

    // The signals toggle renders only once an indicator is selected (ChartWorkspace.svelte).
    await page.getByLabel('Chart indicators').first().click();
    await page.getByRole('option').first().click();
    await page.keyboard.press('Escape');

    const sigBtn = page.locator('.cw-signals-btn');
    await expect(sigBtn, 'charts page must render the signals toggle').toBeVisible({ timeout: 20_000 });

    const borderColor = await sigBtn.evaluate((el) => getComputedStyle(el).borderColor);
    expect(borderColor).toBeTruthy();
    expect(borderColor).not.toMatch(/rgba\s*\(\s*0\s*,\s*0\s*,\s*0\s*,\s*0\s*\)/);
    expect(borderColor.toLowerCase()).not.toBe('transparent');
  });
});
