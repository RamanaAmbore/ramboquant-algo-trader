// The Winners/Losers buckets dedupe a symbol held in multiple accounts (the
// operator reported GMDCLTD appearing twice in the Smallcap winners tab).
// Mocked book: the dashboard reads the deterministic pulse envelope.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

test('Smallcap winners tab has no duplicate symbols', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

  const winCard = page.locator('.wl-tile-win');
  await expect(winCard, 'winners card renders').toBeVisible({ timeout: 20_000 });
  // Click the Smallcap tab (3rd: Underlying, Midcap, Smallcap, …)
  await winCard.locator('.wl-tab:has-text("Smallcap")').click();

  const syms = await winCard.locator('.wl-row .wl-sym').allTextContents();
  const unique = new Set(syms);
  expect(unique.size).toBe(syms.length);
});
