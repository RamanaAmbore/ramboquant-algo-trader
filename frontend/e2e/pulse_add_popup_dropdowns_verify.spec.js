// Add-to-Pulse popup on /pulse (AddToPulseModal.svelte):
//   - the Watchlist target dropdown lists the existing lists + "+ New watchlist"
//   - picking "+ New watchlist" reveals the inline name input
//   - the Type picker after the symbol input offers EQ / FU / CE / PE
//   - the retired standalone "Create" section is gone
//
// Fully mocked (watchlist + books + market status via fixtures) and run against the local
// vite server like every other spec: no dev.ramboq.com, no networkidle, no fixed sleeps.

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockWatchlistApi, PINNED_LIST } from './fixtures/watchlistMock.js';

const DEFAULT_LIST = {
  id: 1, name: 'Default', sort_order: 1, is_default: true, is_pinned: false,
  is_global: false, item_count: 0,
  created_at: '2026-06-04T00:00:00+00:00', updated_at: '2026-06-04T00:00:00+00:00',
};

test.describe('pulse Add popup — watchlist target + type picker', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseEnv(page);
    // registered after mockPulseEnv's empty-list stub so the stateful mock wins
    await mockWatchlistApi(page, { lists: [PINNED_LIST, DEFAULT_LIST] });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  });

  test('watchlist target lists existing lists + "+ New watchlist"; Type picker is EQ/FU/CE/PE', async ({ page }) => {
    const addBtn = page.locator('button.mp-add-btn, [aria-label="Add to watchlist"]').first();
    await expect(addBtn).toBeVisible({ timeout: 20_000 });
    await addBtn.click();

    const modal = page.locator('[role="dialog"][aria-label="Add to Pulse"]');
    await expect(modal).toBeVisible({ timeout: 10_000 });

    // Two section labels: "Watchlist" + "Add symbol".
    const sectionLabels = modal.locator('.mp-add-section-label');
    await expect(sectionLabels).toHaveCount(2);
    await expect(sectionLabels.nth(0)).toHaveText(/watchlist/i);
    await expect(sectionLabels.nth(1)).toHaveText(/add symbol/i);

    // The legacy standalone Create button is gone.
    await expect(modal.getByRole('button', { name: /^Create$/ })).toHaveCount(0);

    // Watchlist target Select: existing lists + "+ New watchlist".
    const wlTrigger = modal.locator('[aria-label="Watchlist"]').first();
    await expect(wlTrigger).toBeVisible();
    await wlTrigger.click();
    const wlNewOption = page.locator('li[role="option"]', { hasText: /\+ New watchlist/ }).first();
    await expect(wlNewOption).toBeVisible();
    await expect(page.locator('li[role="option"]', { hasText: /Default/ }).first()).toBeVisible();

    // Pick "+ New watchlist" — the inline name input appears.
    await wlNewOption.click();
    await expect(modal.locator('input[placeholder*="New watchlist name"]')).toBeVisible();

    // Type Select after the symbol input: EQ / FU / CE / PE (no exchange codes).
    const typeTrigger = modal.locator('[aria-label="Type"]').first();
    await expect(typeTrigger).toBeVisible();
    await typeTrigger.click();
    for (const label of ['EQ', 'FU', 'CE', 'PE']) {
      await expect(page.locator('li[role="option"]', { hasText: new RegExp(`^\\s*${label}\\s*$`) }).first()).toBeVisible();
    }
    for (const retired of ['NSE', 'BSE', 'NFO', 'MCX', 'CDS']) {
      await expect(page.locator('li[role="option"]', { hasText: new RegExp(`^\\s*${retired}\\s*$`) })).toHaveCount(0);
    }

    // Escape closes the open dropdown first, then the popup — press until the popup is gone
    // (the layer stack consumes one Escape per layer; no fixed sleeps).
    await expect(async () => {
      await page.keyboard.press('Escape');
      await expect(modal).toBeHidden({ timeout: 1500 });
    }).toPass({ timeout: 15_000 });
  });
});
