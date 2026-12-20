/**
 * CardHeader.svelte — smoke test across the card surfaces.
 *
 * Validates:
 * 1. /pulse (MarketPulse): Watchlist, Winners, Losers, Positions, Holdings headers
 * 2. /pulse fullscreen: the download button stays inside the header's right zone
 * 3. /dashboard: Chart and Activity card headers
 * 4. /admin/derivatives: derivatives card headers
 * 5. /orders: order card headers
 * 6. /automation: Agents header with its filter chips
 * 7. /automation/activity: Activity header with its toggle
 * 8. /faq: public card headers
 * 9. Theme: algo and public headers both resolve a real title colour
 * 10. CardControls cluster present in the ch-right zone
 * 11. ch-left / ch-middle / ch-right flex structure on a fullscreen-able header
 *
 * Fully mocked (2026-12-17): every surface reads the pinned pulse book, the
 * derivatives strategy, the grammar catalog and market status from fixtures,
 * so each page renders the same headers at any hour. Each assertion waits on
 * an explicit element; there are no skips and no fixed sleeps.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';
import { mockConsoleCliCatalog } from './fixtures/consoleCliCatalog.js';

const TIMEOUT = 30_000;

/** @param {import('@playwright/test').Page} page */
async function mockSurfaces(page) {
  await mockPulseEnv(page, { marketOpen: true });
  await mockDerivativesApi(page);
  await mockMarketStatus(page);
  await mockConsoleCliCatalog(page);
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.route((url) => new URL(url).pathname === '/api/agents/', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
  });
  await page.route((url) => new URL(url).pathname === '/api/admin/execution/mode', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', allowed_modes: ['paper', 'sim', 'replay'], branch: 'dev' }),
    });
  });
  await page.route((url) => new URL(url).pathname === '/api/orders/', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], refreshed_at: new Date().toISOString() }) });
  });
  await page.route('**/api/orders/algo/recent**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }));
  await page.route('**/api/orders/events/recent**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }));
}

test.describe('CardHeader — unified card header component', () => {
  test.beforeEach(async ({ page }) => {
    await mockSurfaces(page);
    await loginAsAdmin(page);
  });

  test('1. /pulse — MarketPulse card headers render (Watchlist, Winners, Losers, Positions, Holdings)', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const headers = page.locator('.card-header');
    await expect(headers.first()).toBeVisible({ timeout: TIMEOUT });
    expect(await headers.count(), 'at least 3 card headers on /pulse').toBeGreaterThanOrEqual(3);

    await expect(page.locator('.card-header .ch-left')).not.toHaveCount(0);
    await expect(page.locator('.card-header .ch-right')).not.toHaveCount(0);
    const chRightButtons = page.locator('.card-header .ch-right button');
    expect(await chRightButtons.count(), 'control buttons in ch-right zones').toBeGreaterThanOrEqual(3);
    await expect(chRightButtons.first()).toBeVisible();
  });

  test('2. /pulse — Fullscreen mode download button alignment', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    // The first header carrying a fullscreen control (the Pinned header has none).
    const header = page.locator('.card-header', { has: page.locator('button[title="Expand to fullscreen"]') }).first();
    await expect(header).toBeVisible({ timeout: TIMEOUT });

    // Hold the header element itself: after the click its fullscreen button
    // retitles, so a locator filtered on that title would stop matching.
    const handle = await header.elementHandle();
    await header.locator('button[title="Expand to fullscreen"]').click();

    // The download button must sit inside the header's right zone, not offset
    // to the left of it. Poll the geometry: the fullscreen layout applies after
    // the click, so the first read may still be mid-transition.
    await expect.poll(() => handle.evaluate((el) => {
      const dl = el.querySelector('button[title*="download" i], [aria-label*="download" i]');
      const right = el.querySelector('.ch-right');
      if (!dl || !right) return false;
      return dl.getBoundingClientRect().x >= right.getBoundingClientRect().x - 2;
    }), { timeout: 10_000 }).toBe(true);
  });

  test('3. /dashboard — Chart and Activity card headers', async ({ page }) => {
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.card-header').first()).toBeVisible({ timeout: TIMEOUT });
    expect(await page.locator('.card-header').count()).toBeGreaterThanOrEqual(1);
    await expect(page.locator('.ch-title').first()).toBeVisible();
  });

  test('4. /admin/derivatives — Derivatives card headers', async ({ page }) => {
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.card-header').first()).toBeVisible({ timeout: TIMEOUT });
    expect(await page.locator('.card-header').count()).toBeGreaterThanOrEqual(1);
    await expect(page.locator('.ch-title').first()).toBeVisible();
  });

  test('5. /orders — ORDER ENTRY and Activity headers', async ({ page }) => {
    await page.goto('/orders', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.card-header').first()).toBeVisible({ timeout: TIMEOUT });
    expect(await page.locator('.card-header').count()).toBeGreaterThanOrEqual(1);
    await expect(page.locator('.ch-title').first()).toBeVisible();
  });

  // Test 6 used to cover /automation/templates, a route removed with the
  // Bracket/Template/GTT system (2026-11). /automation (the agents list) is
  // its replacement and carries the same filter-chip card header.
  test('6. /automation — Agents header with filter chips', async ({ page }) => {
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.card-header').first()).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('.ch-left').first()).toBeVisible();
    await expect(page.locator('.ch-right').first()).toBeVisible();
  });

  test('7. /automation/activity — Activity header with toggle', async ({ page }) => {
    await page.goto('/automation/activity', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.card-header').first()).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('.ch-right').first()).toBeVisible();
  });

  test('8. /faq — Public light/cream theme card headers', async ({ page }) => {
    await page.goto('/faq', { waitUntil: 'domcontentloaded' });
    const firstHeader = page.locator('.card-header').first();
    await expect(firstHeader).toBeVisible({ timeout: TIMEOUT });
    await expect(firstHeader.locator('.ch-title').first()).toBeVisible();
  });

  test('9. Theme coherence — algo vs public layouts resolve a real title colour', async ({ page }) => {
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    const darkTitle = page.locator('.card-header .ch-title').first();
    await expect(darkTitle).toBeVisible({ timeout: TIMEOUT });
    // Algo dark defaults to the white --algo-slate (CardHeader sweep round 3).
    await expect.poll(() => darkTitle.evaluate((el) => getComputedStyle(el).color)).toMatch(/^rgb/);

    // Public FAQ headers are cream cards: a real, opaque background, not transparent.
    await page.goto('/faq', { waitUntil: 'domcontentloaded' });
    const lightHeader = page.locator('.card-header').first();
    await expect(lightHeader).toBeVisible({ timeout: TIMEOUT });
    await expect.poll(() => lightHeader.evaluate((el) => getComputedStyle(el).backgroundColor)).not.toBe('rgba(0, 0, 0, 0)');
  });

  test('10. CardControls integration — search, collapse, fullscreen buttons present in ch-right', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const chRight = page.locator('.card-header .ch-right').first();
    await expect(chRight).toBeVisible({ timeout: TIMEOUT });
    // CardControls renders its buttons directly inside ch-right, no wrapper.
    await expect(chRight.locator('button').first()).toBeVisible();
    expect(await chRight.locator('button').count()).toBeGreaterThanOrEqual(1);
  });

  test('11. No layout breakage on fullscreen — ch-middle spacer preserves flex layout', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const firstHeader = page.locator('.card-header').first();
    await expect(firstHeader).toBeVisible({ timeout: TIMEOUT });

    await expect(firstHeader.locator('.ch-left')).toBeVisible();
    // ch-middle is an empty flex spacer (0 width, so Playwright reports it
    // hidden): assert it is attached, not visible.
    const chMiddle = firstHeader.locator('.ch-middle');
    await expect(chMiddle).toBeAttached();
    await expect(firstHeader.locator('.ch-right')).toBeVisible();

    const midDisplay = await chMiddle.evaluate((el) => getComputedStyle(el).display);
    expect(midDisplay).toBe('flex');
  });
});
