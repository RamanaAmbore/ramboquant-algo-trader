/**
 * navstrip_pmh_gap.spec.js
 *
 * Regression test for the P/M/H gap tweaks: operator asked to reduce the
 * space before the M and H pills in NavStrip's P/M/H row, first to 0.75rem
 * (2026-12-06), then to 0.5rem (2026-12-07), then further to 0.25rem
 * (2026-12-11).
 *
 * `.ps-strip-scroll` is the flex row holding exactly 3 children (the P/M/H
 * `.ps-agg` pills) — its own `gap` is the only thing controlling the space
 * before M and before H (see PositionStrip.svelte's own comment on this rule,
 * which also documents a 2026-12-04 fix ensuring desktop and mobile share the
 * identical gap value — this test pins both).
 *
 * Verifies the computed `gap` is 0.25rem (4px at the default 16px root font)
 * on both desktop and mobile, not the earlier 1rem/0.75rem/0.5rem values.
 *
 * Run:
 *   cd frontend && npx playwright test navstrip_pmh_gap
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const EXPECTED_GAP_PX = 4; // 0.25rem at 16px root font

test.describe('NavStrip P/M/H gap', () => {
  test('desktop: .ps-strip-scroll gap is 0.25rem', async ({ page }) => {
    await loginAsAdmin(page);
    await page.goto('/dashboard');
    const scroll = page.locator('.ps-strip-scroll').first();
    await expect(scroll).toBeVisible({ timeout: 30000 });
    const gap = await scroll.evaluate((el) => getComputedStyle(el).columnGap || getComputedStyle(el).gap);
    expect(parseFloat(gap)).toBeCloseTo(EXPECTED_GAP_PX, 0);
  });

  test('mobile: .ps-strip-scroll gap matches desktop (no override)', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await loginAsAdmin(page);
    await page.goto('/dashboard');
    const scroll = page.locator('.ps-strip-scroll').first();
    await expect(scroll).toBeVisible({ timeout: 30000 });
    const gap = await scroll.evaluate((el) => getComputedStyle(el).columnGap || getComputedStyle(el).gap);
    expect(parseFloat(gap)).toBeCloseTo(EXPECTED_GAP_PX, 0);
  });
});
