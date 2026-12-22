/**
 * Backtest (Replay) panel grid-form structure, against the mocked dead-proxy
 * gate (no prod target, no hand-written login).
 *
 * Verifies the post-15af2e3 rewrite of ReplayPanel:
 *  - .bt-form grid container is visible
 *  - #bt-run-name auto-generated value (backtest-HHMMSS pattern)
 *  - #bt-symbols MultiSelect present
 *  - #bt-from and #bt-to date inputs present
 *  - #bt-rate stepper value is a number
 *  - #bt-agents MultiSelect present
 *  - "Start Backtest" button visible
 *
 * Session comes from the cached loginAsAdmin fixture (no /api/auth/login
 * call). The replay tab only needs the simulator status to be idle.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

// ── spec ─────────────────────────────────────────────────────────────────────

test.describe('/admin/execution — Backtest panel', () => {

  test('Backtest form grid structure renders correctly', async ({ page }) => {
    await page.route('**/api/simulator/status**', (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }),
    }));
    await loginAsAdmin(page);

    // Navigate directly to the Replay tab via query-string shortcut.
    await page.goto('/admin/execution?tab=replay');
    await page.waitForLoadState('domcontentloaded');

    // 1. Wait for the Backtest tab subtitle "historical data" to confirm
    //    the Replay tab is active and ReplayPanel has mounted.
    // The subtitle row is the active tab's header (the `.exec-tab-active`
    // class this spec used no longer exists in src/routes/(algo)/admin/execution).
    const activeTab = page.locator('.exec-tab-subtitle-row');
    await expect(activeTab).toBeVisible({ timeout: 10_000 });
    const subtitle = activeTab.locator('.exec-tab-subtitle');
    await expect(subtitle).toContainText('historical data', { timeout: 8_000 });

    // 2. .bt-form grid container visible.
    const btForm = page.locator('.bt-form');
    await expect(btForm).toBeVisible({ timeout: 8_000 });

    // 3. #bt-run-name is visible and has an auto-generated non-empty value.
    const runName = page.locator('#bt-run-name');
    await expect(runName).toBeVisible();
    const runNameValue = await runName.inputValue();
    expect(runNameValue.trim().length, '#bt-run-name value is empty').toBeGreaterThan(0);
    // Pattern: backtest-HHMMSS (6 digits after the dash).
    expect(runNameValue, `unexpected run-name format: "${runNameValue}"`).toMatch(/^backtest-\d{6}$/);
    console.log(`[backtest_form] auto-generated run name: "${runNameValue}"`);

    // 4. #bt-symbols MultiSelect is present (the MultiSelect component
    //    renders a wrapper div with the given id, not a native <select>).
    const btSymbols = page.locator('#bt-symbols');
    await expect(btSymbols).toBeVisible();

    // 5. #bt-from and #bt-to date inputs are present.
    await expect(page.locator('#bt-from')).toBeVisible();
    await expect(page.locator('#bt-to')).toBeVisible();

    // 6. #bt-rate stepper value is a number (the stepper renders a
    //    <span id="bt-rate"> — not an <input> — showing the integer ms value).
    const rateSpan = page.locator('#bt-rate');
    await expect(rateSpan).toBeVisible();
    const rateText = (await rateSpan.textContent() || '').trim();
    const rateNum = Number(rateText);
    expect(
      Number.isFinite(rateNum) && rateNum > 0,
      `#bt-rate text "${rateText}" is not a positive number`,
    ).toBeTruthy();
    console.log(`[backtest_form] #bt-rate stepper value: ${rateNum} ms`);

    // 7. #bt-agents MultiSelect is present.
    const btAgents = page.locator('#bt-agents');
    await expect(btAgents).toBeVisible();

    // 8. "Start Backtest" button is visible (may be disabled while
    //    symbols/dates are unpopulated — only visibility is checked here).
    const startBtn = page.getByRole('button', { name: /start backtest/i });
    await expect(startBtn).toBeVisible();

    console.log('[backtest_form] all 8 assertions passed');
  });
});
