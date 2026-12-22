/**
 * market_pulse_rename.spec.js
 *
 * The page formerly labelled "Pulse" is now "Market Pulse" everywhere the
 * operator reads it: navbar link (desktop) / hamburger drawer (mobile),
 * the page-header title chip and the document title. The /pulse URL is
 * unchanged. Every API is mocked (mockPulseEnv), so this runs behind a
 * dead API proxy.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

test.describe('Pulse page is labelled "Market Pulse"', () => {
  test.beforeEach(async ({ page }) => {
    await mockPulseEnv(page, { marketOpen: true });
    await loginAsAdmin(page);
    await page.goto('/pulse');
    await expect(page.locator('h1.page-title-chip')).toBeVisible({ timeout: 30_000 });
  });

  test('title chip, document title and URL', async ({ page }) => {
    await expect(page.locator('h1.page-title-chip')).toHaveText('Market Pulse');
    await expect(page).toHaveTitle('Market Pulse | RamboQuant Analytics');
    expect(new URL(page.url()).pathname).toBe('/pulse');
  });

  test('navbar / hamburger entry reads "Market Pulse" (label only)', async ({ page }) => {
    const vw = page.viewportSize()?.width ?? 1400;
    if (vw < 900) {
      await page.getByRole('button', { name: 'Toggle menu' }).click();
      const item = page.locator('.algo-mobile-item', { hasText: /^Market Pulse$/ });
      await expect(item).toBeVisible();
      await expect(page.locator('.algo-mobile-item', { hasText: /^Pulse$/ })).toHaveCount(0);
    } else {
      await expect(page.locator('.algo-nav-btn', { hasText: /^Market Pulse$/ })).toBeVisible();
      await expect(page.locator('.algo-nav-btn', { hasText: /^Pulse$/ })).toHaveCount(0);
    }
  });

  test('no horizontal page overflow with the longer label', async ({ page }) => {
    const vw = page.viewportSize()?.width ?? 1400;
    if (vw < 900) {
      await page.getByRole('button', { name: 'Toggle menu' }).click();
      await expect(page.locator('.algo-mobile-item', { hasText: /^Market Pulse$/ })).toBeVisible();
    }
    const over = await page.evaluate(() => ({
      doc: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      chip: (() => {
        const h = document.querySelector('h1.page-title-chip');
        const r = h.getBoundingClientRect();
        return { left: r.left, right: r.right, vw: window.innerWidth };
      })(),
    }));
    expect(over.doc, 'page scrolls horizontally').toBeLessThanOrEqual(0);
    expect(over.chip.left).toBeGreaterThanOrEqual(0);
    expect(over.chip.right).toBeLessThanOrEqual(over.chip.vw);
  });
});

test('desktop navbar does not overflow at the lg breakpoint (1024px)', async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 800 });
  await mockPulseEnv(page, { marketOpen: true });
  await loginAsAdmin(page);
  await page.goto('/pulse');
  await expect(page.locator('.algo-nav-btn', { hasText: /^Market Pulse$/ })).toBeVisible({ timeout: 30_000 });
  const diff = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(diff, 'page scrolls horizontally at 1024px').toBeLessThanOrEqual(0);
});
