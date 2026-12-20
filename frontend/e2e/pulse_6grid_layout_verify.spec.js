/**
 * /pulse bucket layout (MarketPulse two-column layout).
 *
 * History: this spec began as the 6-bucket 2x3 `.mp-grids6` guard (commit
 * 710a7be0). The layout was later reworked into two flex columns inside
 * `.mp-layout` (Pinned+Watchlist merged into ONE tabbed card, so 5 buckets):
 *
 *   left  column `.mp-col-left`  : pinwatch, winners, losers   (monitoring)
 *   right column `.mp-col-right` : positions, holdings         (the book)
 *
 * >= 1024px the columns sit side by side (flex 4:6); below that they stack.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const LEFT = ['pinwatch', 'winners', 'losers'];
const RIGHT = ['positions', 'holdings'];
const BUCKETS = [...LEFT, ...RIGHT];

async function rectsOf(page) {
  const out = {};
  for (const name of BUCKETS) {
    out[name] = await page.locator(`.mp-bucket-${name}`).evaluate((el) => {
      const r = el.getBoundingClientRect();
      return { top: r.top + window.scrollY, left: r.left + window.scrollX, width: r.width, height: r.height };
    });
  }
  return out;
}

test.describe('/pulse — two-column bucket layout', () => {
  test('desktop 1440x900: left column (pinwatch/winners/losers) beside right column (positions/holdings)', async ({ page }) => {
    test.setTimeout(150_000);
    await page.setViewportSize({ width: 1440, height: 900 });
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.mp-layout', { state: 'visible', timeout: 30_000 });

    for (const name of BUCKETS) {
      await expect(page.locator(`.mp-bucket-${name}`), `section .mp-bucket-${name} should be attached`).toBeAttached({ timeout: 20_000 });
    }
    // Each bucket sits inside its own column.
    for (const name of LEFT) await expect(page.locator(`.mp-col-left > .mp-bucket-${name}`)).toHaveCount(1);
    for (const name of RIGHT) await expect(page.locator(`.mp-col-right > .mp-bucket-${name}`)).toHaveCount(1);

    const dir = await page.locator('.mp-layout').evaluate((el) => getComputedStyle(el).flexDirection);
    expect(dir, '.mp-layout is a row at >=1024px').toBe('row');

    const r = await rectsOf(page);
    const sameRow = (a, b) => Math.abs(a.top - b.top) <= 10;
    expect(sameRow(r.pinwatch, r.positions), 'first left bucket shares a row with first right bucket').toBe(true);
    expect(r.positions.left, 'right column starts right of the left column').toBeGreaterThan(r.pinwatch.left + 200);
    // Left stacks top-down; right stacks top-down.
    expect(r.winners.top).toBeGreaterThan(r.pinwatch.top);
    expect(r.losers.top).toBeGreaterThan(r.winners.top);
    expect(r.holdings.top).toBeGreaterThan(r.positions.top);
    // Width ratio 4:6 (left narrower than right), neither full width.
    expect(r.pinwatch.width).toBeGreaterThan(100);
    expect(r.positions.width).toBeGreaterThan(r.pinwatch.width);
    expect(r.positions.width).toBeLessThan(1400);

    // (pinwatch's header is the Pinned/Watchlist tab strip, not a label)
    for (const name of BUCKETS.filter((n) => n !== 'pinwatch')) {
      await expect(page.locator(`.mp-bucket-${name} .mp-bucket-label`).first(),
        `${name} should have a header label`).toBeAttached();
    }
  });

  test('mobile 800x900: both columns stack vertically with no horizontal scroll', async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 800, height: 900 });
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.mp-layout', { state: 'visible', timeout: 30_000 });
    for (const name of BUCKETS) {
      await expect(page.locator(`.mp-bucket-${name}`)).toBeAttached({ timeout: 20_000 });
    }

    const dir = await page.locator('.mp-layout').evaluate((el) => getComputedStyle(el).flexDirection);
    expect(dir, '.mp-layout is a column below 1024px').toBe('column');

    // DOM order of the stack: left column buckets, then right column buckets.
    const r = await rectsOf(page);
    const tops = BUCKETS.map((n) => r[n].top);
    for (let i = 1; i < tops.length; i++) {
      expect(tops[i], `${BUCKETS[i]} top must be below ${BUCKETS[i - 1]}`).toBeGreaterThan(tops[i - 1]);
    }
    const hasHScroll = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
    expect(hasHScroll, 'no horizontal scroll on 800px').toBe(false);
  });
});
