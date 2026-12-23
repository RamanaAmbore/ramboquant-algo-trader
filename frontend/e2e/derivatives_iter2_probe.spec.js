/**
 * DOM-structure probe for /admin/derivatives (mocked, deterministic).
 *
 * Guards that, with one held F&O leg and a strategy-analytics response,
 * the page renders its core containers (Payoff card, Legs scroller) and
 * throws no page errors. Formerly a live-dev probe that only logged; it
 * also crashed on SVG nodes (`className` is an SVGAnimatedString there).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi } from './fixtures/derivMock.js';

test.setTimeout(60_000);

test('derivatives page DOM: core containers render, no page errors', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', (err) => pageErrors.push(err.message));

  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page);

  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.opt-payoff').first()).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.cand-row').first()).toBeVisible({ timeout: 20_000 });
  // The chart draws after the card shell; wait for it so the class scan is not a race.
  await expect(page.locator('[class*="payoff-svg"]').first()).toBeAttached({ timeout: 20_000 });

  // SVG-safe class scan (SVG nodes expose className as an SVGAnimatedString).
  const classes = await page.evaluate(() => {
    const set = new Set();
    document.querySelectorAll('[class]').forEach((el) => {
      (el.getAttribute('class') || '').split(/\s+/).forEach((c) => {
        if (c.startsWith('opt-') || c.startsWith('payoff') || c.startsWith('cand')) set.add(c);
      });
    });
    return [...set];
  });
  expect(classes).toContain('opt-payoff');
  expect(classes).toContain('cand-scroll');
  expect(classes.some((c) => c.startsWith('payoff-svg'))).toBe(true);

  expect(pageErrors.filter((e) => !/ResizeObserver/.test(e))).toHaveLength(0);
});
