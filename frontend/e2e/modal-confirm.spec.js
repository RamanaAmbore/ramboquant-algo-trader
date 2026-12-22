/**
 * modal-confirm.spec.js — ConfirmModal (migrated to ModalShell) behavior.
 *
 * Trigger: /strategies → × delete button on any strategy row.
 * ConfirmModal renders role="dialog" via ModalShell after migration.
 *
 * All tests dismiss without confirming — no data is modified.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { capsForRole } from '../src/lib/rbac.js';

// One deletable (non-system) strategy, so the × delete control is always present.
const MOCK_STRATEGIES = {
  rows: [{
    id: 7, slug: 'mock-strategy', name: 'Mock strategy', is_active: true,
    realised_pnl: 0, unrealised_pnl: 0, capacity_cap_inr: 100000,
    target_volatility: 0.1, is_system: false,
  }],
};

test.describe('ConfirmModal — open/close/ESC/backdrop', () => {
  test.beforeEach(async ({ page }) => {
    await page.route('**/api/strategies**', (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify(MOCK_STRATEGIES),
    }));
    await loginAsAdmin(page);
    // The strategy edit/delete controls are gated on manage_own_strategies,
    // held by designated and trader (not admin). Sign in as a designated role.
    await page.route('**/api/auth/whoami', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ role: 'designated', caps: capsForRole('designated') }),
    }));
  });

  async function openConfirm(page) {
    await page.goto('/strategies', { waitUntil: 'domcontentloaded' });
    const deleteBtn = page.locator('button', { hasText: /^×$/ }).first();
    await expect(deleteBtn).toBeVisible({ timeout: 20_000 });
    await deleteBtn.click();
    // ConfirmModal renders <ModalShell role="dialog"> with a static aria-label;
    // the per-call title lives in .cm-title. Match the delete prompt by title.
    const modal = page.getByRole('dialog').filter({
      has: page.locator('.cm-title', { hasText: 'Delete strategy mock-strategy?' }),
    });
    await expect(modal).toBeVisible({ timeout: 5000 });
    return modal;
  }

  test('ConfirmModal opens on delete click with role=dialog', async ({ page }) => {
    const modal = await openConfirm(page);
    await expect(modal).toHaveAttribute('aria-modal', 'true');
  });

  test('ConfirmModal closes on ESC key press', async ({ page }) => {
    const modal = await openConfirm(page);
    await page.keyboard.press('Escape');
    await expect(modal).not.toBeVisible({ timeout: 3000 });
  });

  test('ConfirmModal closes on Cancel button click', async ({ page }) => {
    const modal = await openConfirm(page);
    const cancelBtn = page.locator('.cm-cancel, button:has-text("Cancel"), button:has-text("No")').first();
    await expect(cancelBtn).toBeVisible();
    await cancelBtn.click();
    await expect(modal).not.toBeVisible({ timeout: 3000 });
  });

  test('ConfirmModal closes on backdrop click', async ({ page }) => {
    const modal = await openConfirm(page);
    // Click top-left corner — outside the modal panel, on the backdrop
    await page.mouse.click(10, 10);
    await expect(modal).not.toBeVisible({ timeout: 3000 });
  });
});
