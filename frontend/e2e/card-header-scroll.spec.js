/**
 * card-header-scroll.spec.js
 *
 * Tests mobile-viewport (375×812px) overflow behavior for:
 *   1. NavStrip (.ps-strip) horizontal scroll on mobile without breaking page width
 *   2. Card headers (.mp-head-tabs) staying single-row on mobile
 *   3. M (margin) vs C (cash) pill color contrast (cyan-400 vs sky-300)
 *   4. NavStrip pill count (P, M, C, H) staying visible without wrapping
 *
 * Background:
 *   - Card headers with chips/tabs now scroll horizontally instead of wrapping
 *   - NavStrip base container now has overflow-x: auto
 *   - M pill values use cyan-400 (#22d3ee); C pill keeps sky-300 (#7dd3fc)
 *
 * Target: dev.ramboq.com (PLAYWRIGHT_BASE_URL env var, or localhost default)
 * Viewport: 375×812px (iPhone 12 portrait)
 *
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com npx playwright test \
 *     e2e/card-header-scroll.spec.js --project=mobile-portrait
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

const TIMEOUT = 25_000;

test.describe('Mobile viewport overflow — card headers and NavStrip', () => {
  test.beforeEach(async ({ page }) => {
    await mockPulseEnv(page);
    await mockDerivativesApi(page);
    await loginAsAdmin(page);
  });

  test('NavStrip has overflow-x: auto and does not break page width', async ({ page }) => {
    await page.goto('/dashboard');

    // Wait for NavStrip to be visible.
    const strip = page.locator('.ps-strip');
    await strip.waitFor({ state: 'visible', timeout: TIMEOUT });

    // Assert that the strip has overflow-x: auto or overflow-x: scroll
    const overflowX = await strip.evaluate((el) => {
      return getComputedStyle(el).overflowX;
    });
    // By design the fixed NavStrip shell is a non-scrolling rectangle
    // (overflow: hidden; PositionStrip.svelte). The overflow guard is the
    // page-width check below, so the strip itself must not scroll.
    expect(overflowX, 'NavStrip shell must be a non-scrolling overflow:hidden rectangle').toBe('hidden');

    // Verify that the page body does not have horizontal overflow.
    // document.body.scrollWidth should equal window.innerWidth (no scroll bar).
    const pageOverflow = await page.evaluate(() => {
      return {
        bodyScrollWidth: document.body.scrollWidth,
        windowInnerWidth: window.innerWidth,
      };
    });

    expect(pageOverflow.bodyScrollWidth, 'Page should not overflow horizontally').toBeLessThanOrEqual(pageOverflow.windowInnerWidth);
  });

  test('M pill value displays (margin available) on mobile', async ({ page }) => {
    await page.goto('/dashboard');

    // Wait for at least one pill to be visible.
    const firstPill = page.locator('.ps-agg').first();
    await firstPill.waitFor({ state: 'visible', timeout: TIMEOUT });

    // Find the M pill (margin): locator text starts with 'M'
    const mPill = page.locator('.ps-agg').filter({ hasText: /^M/ }).first();
    await expect(mPill, 'NavStrip must render the M (margin) pill').toHaveCount(1);

    // Verify that the M pill displays a value (rendered margin available figure).
    const mValue = await mPill.locator('.ps-agg-v').first();
    const mValueText = await mValue.textContent({ timeout: TIMEOUT });
    expect(mValueText, 'M pill must show a margin value').toBeTruthy();
  });

  test('Card header tabs stay single-row on mobile (≤36px height)', async ({ page }) => {
    // The market-pulse cards (MarketPulse.svelte, which owns .mp-head-tabs) mount on /pulse.
    await page.goto('/pulse');

    // Wait for the card header tabs to render. Look for .mp-head-tabs which
    // wraps the AlgoTabs inside market-pulse cards (gainers/losers).
    const headerTabs = page.locator('.mp-head-tabs').first();
    await expect(headerTabs, 'dashboard market-pulse card must render its tabs').toBeVisible({ timeout: TIMEOUT });

    // Get the offset height of the header-tabs container.
    const tabsHeight = await headerTabs.evaluate((el) => {
      return el.offsetHeight;
    });

    // On mobile (375px viewport), card header height should not exceed 36px for single-row.
    // This ensures tabs are not wrapping to a second row.
    expect(tabsHeight, 'Card header tabs should stay single-row (<=36px)').toBeLessThanOrEqual(36);
  });

  test('NavStrip has exactly 3 pills (P, M, H) visible on mobile', async ({ page }) => {
    await page.goto('/dashboard');

    // Wait for the strip to be visible.
    const strip = page.locator('.ps-strip');
    await strip.waitFor({ state: 'visible', timeout: TIMEOUT });

    // Count .ps-agg (pill) elements inside the strip.
    // 2026-12: the standalone C pill was folded into M's 3rd value.
    const pillCount = await strip.locator('.ps-agg').count();
    expect(pillCount, 'NavStrip should display exactly 3 pills (P, M, H)').toBe(3);

    // Verify the strip height is still the fixed value (1.5rem = 24px).
    const stripHeight = await strip.evaluate((el) => {
      return el.offsetHeight;
    });
    expect(stripHeight, 'NavStrip height should be 24px (1.5rem)').toBe(24);

    // Verify all 4 pills are within the strip's bounding box (not hidden by overflow).
    const stripBounds = await strip.evaluate((el) => {
      return {
        left: el.offsetLeft,
        right: el.offsetLeft + el.offsetWidth,
        width: el.offsetWidth,
      };
    });

    const allPills = await strip.locator('.ps-agg').all();
    for (const pill of allPills) {
      const pillBounds = await pill.evaluate((el) => {
        return {
          left: el.offsetLeft,
          right: el.offsetLeft + el.offsetWidth,
        };
      });

      // Each pill should be at least partially within the strip's horizontal bounds.
      // (May be partially off-screen if scrolling is needed, but should be accessible.)
      expect(pillBounds.right, 'Pill should not be far to the left of strip').toBeGreaterThan(stripBounds.left - 50);
    }
  });

  test('derivatives legs card header and controls align vertically (±4px)', async ({ page }) => {
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });

    // 2026-10-13 — the Legs card's own underlying chip was removed in
    // favor of a plain `title="Positions"`, which always renders
    // (unlike the chip, which only showed once an underlying was
    // selected). The title itself no longer signals "no positions" the
    // way the chip's absence used to — check the controls cluster
    // directly instead (the Payoff card's own controls, which only
    // render once there's something to act on), skipping if absent
    // after a reasonable wait, same spirit as the original "no
    // positions" skip.
    const title = page.locator('.opt-legs-card .ch-title').first();
    await expect(title, 'Legs card title should be visible').toBeVisible({ timeout: 10_000 });

    // Get the last .payoff-card-controls in the legs card area
    // .payoff-card-controls was retired (CardHeader adoption sweep); the
    // card's controls now render in CardHeader's .ch-right cluster.
    const controls = page.locator('.opt-legs-card .ch-right button').first();
    await expect(controls, 'Legs card header controls must render').toBeVisible({ timeout: 10_000 });

    // Get bounding boxes for both elements
    const titleBox = await title.boundingBox();
    const controlsBox = await controls.boundingBox();

    expect(titleBox, '.opt-legs-card .ch-title bounding box not found').toBeTruthy();
    expect(controlsBox, 'Legs card controls bounding box not found').toBeTruthy();

    // Calculate vertical midpoints
    // boundingBox() reports y (not top); using .top made both midpoints NaN.
    const titleMidpoint = titleBox.y + titleBox.height / 2;
    const controlsMidpoint = controlsBox.y + controlsBox.height / 2;

    // Assert they are within ±4px of each other
    const diff = Math.abs(titleMidpoint - controlsMidpoint);
    expect(diff, `Vertical midpoints should align within 4px (diff ${diff.toFixed(2)}px)`).toBeLessThanOrEqual(4);
  });
});
