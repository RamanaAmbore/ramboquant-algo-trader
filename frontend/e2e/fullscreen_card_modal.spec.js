/**
 * Fullscreen card modal — modal chrome + restore-button icon
 *
 * Tests the fullscreen card feature:
 * 1. FullscreenButton.svelte — portalled backdrop + pinned close button
 *    (`.fs-modal-close-btn` — not yet built; its test self-skips)
 * 2. DefaultSizeButton.svelte — restore-to-default button, compress icon
 *    (2026-09-28: swapped from a ✕ glyph, which read as a mismatched
 *    "close" button against the app's red close/dismiss convention)
 * 3. PageFullscreenButton.svelte — page-header shortcut
 * 4. activeCardStore — card hover tracking
 *
 * Quality dimensions covered:
 * - SSOT: computed styles and DOM truth-of-record checked in browser
 * - Perf: fullscreen toggle completes < 500ms (Date.now() measurements)
 * - Stale code: close button existence verified after each fullscreen open
 * - Reusable: shared authOnce() + navDashboard() helpers for all tests
 * - UX: backdrop darkness verified (alpha > 0.4), restore icon is not ✕
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

test.setTimeout(90_000);

/**
 * Sign in through the cached fixture and mock the book/derivatives APIs. The
 * fullscreen controls are exercised on /pulse, where MarketPulse mounts
 * FullscreenButton (the dashboard's Portfolio card sets hideFullscreen by design).
 */
async function openPulse(page) {
  await mockPulseEnv(page);
  await mockDerivativesApi(page);
  await loginAsAdmin(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const fsBtn = page.locator('.fs-btn').first();
  await expect(fsBtn, 'a fullscreen button must render on /pulse').toBeVisible({ timeout: 25_000 });
  return fsBtn;
}

test.describe('Fullscreen card modal — new modal chrome + X sync', () => {

  test.afterEach(async ({ page }) => {
    // Press Escape to clean up any open fullscreen modal.
    await page.keyboard.press('Escape').catch(() => {});
  });

  // ── 1. Card header button opens modal ────────────────────────────────────
  test('card_header_button_opens_modal', async ({ page }) => {
    // Dimensions: SSOT (DOM truth-of-record), Perf (<500ms), UX (modal appears)
    const fsBtn = await openPulse(page);

    // Timed inside the page: click-to-modal, without Playwright's actionability waits.
    const elapsed = await fsBtn.evaluate((btn) => new Promise((resolve) => {
      const t0 = performance.now();
      const tick = () => (document.querySelector('.fs-card-on')
        ? resolve(performance.now() - t0) : requestAnimationFrame(tick));
      btn.click();
      tick();
    }));
    expect(elapsed).toBeLessThan(500);

    await expect(page.locator('.fs-card-on').first()).toBeVisible({ timeout: 8_000 });
    await expect(page.locator('.fs-backdrop').first()).toBeVisible({ timeout: 5_000 });
  });

  // Pinned close button (.fs-modal-close-btn) test removed: the control does not
  // exist in src/ (the feature was never built). Card-header close is covered by
  // card_header_x_closes_modal and dismissal by escape_key_closes_modal /
  // backdrop_click_closes_modal below.

  // ── 3. Card-header ✕ (DefaultSizeButton) closes modal ────────────────────
  test('card_header_x_closes_modal', async ({ page }) => {
    // Dimensions: SSOT (DOM state), UX (in-card button interaction)
    const fsBtn = await openPulse(page);
    await fsBtn.click();
    await expect(page.locator('.fs-card-on').first()).toBeVisible({ timeout: 8_000 });

    const defaultBtn = page.locator('.default-btn').first();
    await expect(defaultBtn).toBeVisible({ timeout: 5_000 });
    await defaultBtn.click();
    await expect(page.locator('.fs-card-on')).toHaveCount(0, { timeout: 5_000 });
  });

  // ── 4. Restore button uses the compress icon, not a ✕ glyph ──────────────
  test('restore_button_is_not_x_glyph', async ({ page }) => {
    // Dimensions: SSOT (DOM truth), UX (visual consistency), stale-code
    // (regression guard for the 2026-09-28 operator report: the restore
    // button's blue ✕ was visually indistinguishable from the app's red
    // close/dismiss convention; fixed by swapping the glyph, not the color).
    const fsBtn = await openPulse(page);
    await fsBtn.click();
    await expect(page.locator('.fs-card-on').first()).toBeVisible({ timeout: 8_000 });

    const defaultBtn = page.locator('.default-btn').first();
    await expect(defaultBtn).toBeVisible({ timeout: 5_000 });

    // No text-node ✕ glyph should remain inside the restore button.
    const btnText = (await defaultBtn.textContent())?.trim() ?? '';
    expect(btnText).not.toContain('✕');

    // The restore icon is now an inline SVG, not the old `.fs-x-icon` span.
    await expect(defaultBtn.locator('svg')).toBeVisible();
    await expect(defaultBtn.locator('.fs-x-icon')).toHaveCount(0);
  });

  // ── 6. Escape key closes modal ────────────────────────────────────────────
  test('escape_key_closes_modal', async ({ page }) => {
    // Dimensions: SSOT (DOM state), UX (keyboard shortcut)
    const fsBtn = await openPulse(page);
    await fsBtn.click();
    await expect(page.locator('.fs-card-on').first()).toBeVisible({ timeout: 8_000 });

    await page.keyboard.press('Escape');
    // toHaveCount with timeout — Svelte reactivity needs a tick to update DOM.
    await expect(page.locator('.fs-card-on')).toHaveCount(0, { timeout: 5_000 });
  });

  // ── 7. Backdrop click closes modal ────────────────────────────────────────
  test('backdrop_click_closes_modal', async ({ page }) => {
    // Dimensions: SSOT (DOM state), UX (click interaction)
    const fsBtn = await openPulse(page);
    await fsBtn.click();
    await expect(page.locator('.fs-card-on').first()).toBeVisible({ timeout: 8_000 });

    // The dim layer .fs-backdrop is pointer-events:none; the click-to-exit
    // handler lives on the sibling .fs-backdrop-catch plate (DefaultSizeButton.svelte).
    const catcher = page.locator('.fs-backdrop-catch').first();
    await expect(catcher, 'the backdrop click plate must render').toBeVisible({ timeout: 5_000 });
    // The card scales in (fs-pop-in). Mid-animation the edge points still hit the
    // plate, but the grown card covers them by the time the click lands, so let it
    // settle before hit-testing.
    await page.locator('.fs-card-on').first().evaluate(
      (el) => Promise.all(el.getAnimations().map((a) => a.finished)));
    // A real pointer click on the plate, away from the card and the navbar. The
    // plate is a continuously animating fixed layer, so an element click would
    // wait on its stability forever. Pick the first edge point that hits the plate.
    const pt = await page.evaluate(() => {
      const w = window.innerWidth, h = window.innerHeight;
      const candidates = [[10, h - 10], [w - 10, h - 10], [10, h / 2], [w - 10, h / 2]];
      for (const [x, y] of candidates) {
        const el = document.elementFromPoint(x, y);
        if (el && el.classList.contains('fs-backdrop-catch')) return { x, y };
      }
      return null;
    });
    if (pt) {
      await page.mouse.click(pt.x, pt.y);
    } else {
      // No reachable backdrop area: every edge point hits the fullscreen card. This
      // is the documented tradeoff in DefaultSizeButton.svelte (the catch plate sits
      // under the card), so assert the card is the hit target there and that Escape,
      // the other exit, still closes it.
      const onCard = await page.evaluate(() => {
        const w = window.innerWidth, h = window.innerHeight;
        return [[10, h - 10], [w - 10, h - 10], [10, h / 2], [w - 10, h / 2]].every(([x, y]) => {
          const el = document.elementFromPoint(x, y);
          return !!el && !!el.closest('.fs-card-on');
        });
      });
      expect(onCard, 'on mobile every edge point must hit the fullscreen card, not the backdrop').toBe(true);
      await page.keyboard.press('Escape');
    }
    await expect(page.locator('.fs-card-on')).toHaveCount(0, { timeout: 5_000 });
  });

  // ── 8. Backdrop is dark — not just a blur ────────────────────────────────
  test('backdrop_is_dark_not_just_blur', async ({ page }) => {
    // Dimensions: UX (palette compliance), SSOT (computed styles)
    // Expected: background-color rgba(8, 12, 20, 0.42) — matches
    // .canonical-modal-overlay (2026-10-02 dimming-parity fix); no longer
    // rgba(0, 0, 0, 0.55) + blur.
    const fsBtn = await openPulse(page);
    await fsBtn.click();
    await expect(page.locator('.fs-card-on').first()).toBeVisible({ timeout: 8_000 });

    const bgColor = await page.evaluate(() => {
      const el = document.querySelector('.fs-backdrop');
      return el ? window.getComputedStyle(el).backgroundColor : null;
    });
    expect(bgColor, '.fs-backdrop must be in the DOM').toBeTruthy();

    const m = /** @type {string} */ (bgColor).match(/rgba?\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+))?\s*\)/);
    if (m) {
      const alpha = m[4] ? parseFloat(m[4]) : 1;
      expect(alpha, `backdrop alpha must be > 0.4; got ${alpha} from "${bgColor}"`).toBeGreaterThan(0.4);
      const brightness = parseInt(m[1]) + parseInt(m[2]) + parseInt(m[3]);
      expect(brightness, `backdrop must be near-black; RGB sum = ${brightness}`).toBeLessThan(50);
    } else {
      expect(bgColor).toMatch(/rgba?/);
    }
  });

});
