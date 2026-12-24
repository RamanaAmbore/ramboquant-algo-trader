/**
 * algo-timestamp.spec.js — AlgoTimestamp header clock (issue #50)
 *
 * The page-header clock renders ONE dual-timezone "now" time as plain text:
 *   <span class="ats-group"><span class="ats-now">…</span></span>
 * No last-refreshed twin, no "|" separator, no <button>, no tap flip on
 * mobile. The clock sits inside the scrolling `.ats-scroll` container so the
 * `.page-header` never wraps. The last-refreshed time also no longer appears
 * in the RefreshButton tooltip.
 *
 * Every API the page needs is mocked (derivatives fixtures + open market);
 * the dead API proxy fails any unmocked call loudly.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockDerivativesApi, blockLiveTicks } from './fixtures/derivMock.js';

const PAGE = '/admin/derivatives';

test.describe('AlgoTimestamp — single plain-text clock', () => {
  test.beforeEach(async ({ page }) => {
    await mockMarketStatus(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page);
    await loginAsAdmin(page);
    await page.goto(PAGE, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.ats-group').first()).toBeVisible({ timeout: 15_000 });
  });

  test('exactly one timestamp renders, in IST · EST/EDT format', async ({ page }) => {
    await expect(page.locator('.page-header .ats-now')).toHaveCount(1);
    const text = (await page.locator('.ats-now').first().textContent()) || '';
    expect(text).toMatch(/IST/);
    expect(text).toMatch(/EST|EDT/);
    expect(text).toMatch(/\d{1,2}:\d{2}/);
  });

  test('no separator and no refresh twin, even after a refresh', async ({ page }) => {
    await expect(page.locator('.ats-sep')).toHaveCount(0);
    await expect(page.locator('.ats-refresh')).toHaveCount(0);
    const rfBtn = page.locator('button.rf-btn').first();
    await expect(rfBtn).toBeVisible({ timeout: 12_000 });
    await rfBtn.click({ force: true });
    await expect(rfBtn).toBeEnabled({ timeout: 15_000 });
    await expect(page.locator('.ats-sep')).toHaveCount(0);
    await expect(page.locator('.ats-refresh')).toHaveCount(0);
    await expect(page.locator('.ats-now')).toHaveCount(1);
  });

  test('the clock is plain text, not a button', async ({ page }) => {
    const group = page.locator('.ats-group').first();
    expect(await group.evaluate((el) => el.tagName)).not.toBe('BUTTON');
    await expect(page.locator('button.ats-group')).toHaveCount(0);
    expect(await group.evaluate((el) => el.closest('button'))).toBeNull();
  });

  test('the RefreshButton tooltip has no "Last refreshed" line', async ({ page }) => {
    const rfBtn = page.locator('button.rf-btn').first();
    await expect(rfBtn).toBeVisible({ timeout: 12_000 });
    await rfBtn.click({ force: true });
    await expect(rfBtn).toBeEnabled({ timeout: 15_000 });
    const title = (await rfBtn.getAttribute('title')) || '';
    expect(title).toMatch(/Market:/);
    expect(title).not.toMatch(/Last refreshed/i);
  });

  test('a tap on the clock changes nothing (no flip) on any viewport', async ({ page }) => {
    const now = page.locator('.ats-now').first();
    const before = ((await now.textContent()) || '').trim();
    await page.locator('.ats-group').first().click({ force: true });
    await expect(now).toBeVisible();
    expect(await now.evaluate((el) => getComputedStyle(el).opacity)).toBe('1');
    expect(((await now.textContent()) || '').trim()).toBe(before);
    await expect(page.locator('.ats-refresh')).toHaveCount(0);
  });

  test('the header stays on one row and the clock lives inside .ats-scroll', async ({ page }) => {
    const header = page.locator('.page-header').first();
    const box = await header.boundingBox();
    expect(box, 'header has a layout box').toBeTruthy();
    // One row (a wrapped 2-row header is roughly double); same bound as page_header_nowrap_mobile.
    expect(box.height).toBeLessThanOrEqual(48);
    expect(await page.locator('.ats-scroll .ats-group').count()).toBe(1);
    const gBox = await page.locator('.ats-group').first().boundingBox();
    expect(gBox.y).toBeGreaterThanOrEqual(box.y);
    expect(gBox.y + gBox.height).toBeLessThanOrEqual(box.y + box.height + 2);
  });

  test('at 320px the header does not wrap and the page does not overflow horizontally', async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    const header = page.locator('.page-header').first();
    await expect(page.locator('.ats-now').first()).toBeVisible();
    await expect.poll(async () => (await header.boundingBox())?.height ?? 999, { timeout: 5_000 }).toBeLessThanOrEqual(48);
    const m = await page.evaluate(() => ({
      docW: document.documentElement.scrollWidth,
      vpW: window.innerWidth,
      actionsRight: document.querySelector('.page-header-actions')?.getBoundingClientRect().right ?? 0,
    }));
    expect(m.docW).toBeLessThanOrEqual(m.vpW + 1);
    expect(m.actionsRight).toBeLessThanOrEqual(m.vpW + 1);
  });
});
