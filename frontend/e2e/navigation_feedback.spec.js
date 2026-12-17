/**
 * navigation_feedback.spec.js
 *
 * Verifies the navigation loading indicator (top-bar progress strip) and the
 * hover-preload behaviour. Runs local (default baseURL) with mocked /api calls.
 *
 * Quality dimensions checked (per feedback_test_dimensions.md):
 *  1. SSOT — NavigationIndicator is the single component mounted once per
 *     layout root; no duplicate indicators.
 *  2. Performance — indicator appears shortly after the click and clears once
 *     the target page lands.
 *  3. Stale-code grep — the layouts and component still expose the shared
 *     start()/complete() contract (static read, relative paths only).
 *  4. Reusable-component usage — NavigationIndicator used in both the algo and
 *     public layouts (not duplicated inline).
 *  5. UX colour + element consistency — algo variant carries the cyan class,
 *     public variant the gold class.
 *
 * Every test runs on every project: the nav control is picked by viewport
 * (desktop inline nav vs. hamburger drawer), so no test is skipped.
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { loginAsAdmin } from './fixtures/auth.js';

const ALGO_LAYOUT = new URL('../src/routes/(algo)/+layout.svelte', import.meta.url);
const PUB_LAYOUT = new URL('../src/routes/(public)/+layout.svelte', import.meta.url);
const INDICATOR = new URL('../src/lib/NavigationIndicator.svelte', import.meta.url);

// Algo nav is inline at lg (1024px); public nav is inline at md (768px).
const ALGO_INLINE_MIN = 1024;
const PUB_INLINE_MIN = 768;

/**
 * Mock the APIs the layouts poll on load, so no request leaves the local server.
 * Admin caps come from a mocked whoami; unmocked /api calls answer 404.
 * @param {import('@playwright/test').Page} page
 */
async function mockNavApi(page) {
  await page.routeWebSocket(/\/ws\//, () => {});
  await page.route('**/api/auth/whoami', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ username: 'rambo', role: 'admin', display_name: 'Test Operator', caps: [] }),
  }));
  await page.route('**/api/charts/paper-status', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ branch: 'dev', enabled: false, paper_trading_mode: true, effective_mode: 'paper', shadow_mode: false, open_order_count: 0 }),
  }));
  await page.route('**/api/**', (route) => route.fulfill({ status: 404, contentType: 'application/json', body: '{"detail":"not mocked"}' }));
}

/**
 * Wait until the layout has hydrated. A nav click before hydration is a plain
 * full-page load, and a click after the router is live but before the layout
 * component initialises is a client navigation with no onNavigate listener, so
 * no indicator mounts. In dev builds Svelte stamps `__svelte_meta` on each
 * element it creates, which only happens once the layout's script has run.
 * The local dev server is the test target, so that marker is the signal.
 * @param {import('@playwright/test').Page} page
 * @param {string} navSelector nav control of the layout under test
 */
async function waitForHydration(page, navSelector) {
  await page.waitForFunction((sel) => {
    const el = document.querySelector(sel);
    return !!el && Object.keys(el).some((k) => k.startsWith('__svelte'));
  }, navSelector, { timeout: 15_000 });
}

/**
 * SvelteKit runs onNavigate only after the target route's chunk has loaded, so
 * a cold dev-server compile of that chunk would delay the indicator past its
 * budget. Visit each target once in a throwaway context so the measured click
 * sees a warm route, the same state a returning visitor gets.
 * @param {import('@playwright/test').Browser} browser
 * @param {string[]} paths
 * @param {boolean} signedIn
 * @param {string} navSelector
 */
async function warmRoutes(browser, paths, signedIn, navSelector) {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  if (signedIn) await loginAsAdmin(page);
  await mockNavApi(page);
  for (const path of paths) {
    await page.goto(path, { waitUntil: 'domcontentloaded' });
    await waitForHydration(page, navSelector);
  }
  await ctx.close();
}

/**
 * Resolve an algo nav destination: the inline button on desktop, or the drawer
 * item (opening the hamburger first) on narrow viewports. Returns the locator
 * to click, so the indicator wait can start immediately before the click.
 */
async function algoNavTarget(page, label) {
  const width = page.viewportSize()?.width ?? 0;
  if (width >= ALGO_INLINE_MIN) {
    const btn = page.locator('button.algo-nav-btn', { hasText: label }).first();
    await expect(btn).toBeVisible();
    return btn;
  }
  await page.locator('button.algo-hamburger').first().click();
  const item = page.locator('button.algo-mobile-item', { hasText: label }).first();
  await expect(item).toBeVisible();
  return item;
}

/** Resolve a public nav destination: inline link on desktop, drawer link on narrow. */
async function pubNavTarget(page, label) {
  const width = page.viewportSize()?.width ?? 0;
  if (width >= PUB_INLINE_MIN) {
    const link = page.locator('a.pub-nav-btn', { hasText: label }).first();
    await expect(link).toBeVisible();
    return link;
  }
  await page.locator('button.pub-hamburger').first().click();
  const item = page.locator('a.pub-mobile-item', { hasText: label }).first();
  await expect(item).toBeVisible();
  return item;
}

/**
 * Click `target` and measure the indicator. The attached-wait is armed
 * immediately before the click, so a fast transition is still caught; the
 * attach must land within `appearMs`. The indicator must clear once the
 * target page has landed.
 */
async function clickAndAssertIndicator(page, target, { appearMs = 800, clearMs = 3500, variant = '' } = {}) {
  const selector = variant ? `.nav-indicator.nav-indicator-${variant}` : '.nav-indicator';
  const attached = page.locator(selector).waitFor({ state: 'attached', timeout: appearMs });
  const t0 = Date.now();
  await target.click();
  await attached;
  expect(Date.now() - t0, `indicator should appear within ${appearMs}ms of click`).toBeLessThan(appearMs);
  await expect(page.locator('.nav-indicator')).toBeHidden({ timeout: clearMs });
}

// ════════════════════════════════════════════════════════════════════════════
// Algo layout (signed-in workspace)
// ════════════════════════════════════════════════════════════════════════════
test.describe('Navigation indicator — algo layout', () => {
  test.describe.configure({ mode: 'serial' });

  test.beforeAll(async ({ browser }) => {
    await warmRoutes(browser, ['/pulse', '/orders', '/charts'], true, '.algo-nav-btn, .algo-hamburger');
  });

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockNavApi(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.algo-nav-btn:visible, .algo-hamburger:visible').first()).toBeVisible();
    await waitForHydration(page, '.algo-nav-btn, .algo-hamburger');
  });

  test('indicator appears and disappears on nav click', async ({ page }) => {
    await clickAndAssertIndicator(page, await algoNavTarget(page, 'Orders'));
  });

  test('only one indicator is mounted while active (no duplicates)', async ({ page }) => {
    const target = await algoNavTarget(page, 'Orders');
    const attached = page.locator('.nav-indicator').waitFor({ state: 'attached', timeout: 800 });
    await target.click();
    await attached;
    await expect(page.locator('.nav-indicator')).toHaveCount(1);
  });

  test('Charts nav click shows indicator', async ({ page }) => {
    await clickAndAssertIndicator(page, await algoNavTarget(page, 'Charts'), { clearMs: 5000 });
  });

  test('indicator uses the algo variant (cyan class)', async ({ page }) => {
    const target = await algoNavTarget(page, 'Orders');
    const attached = page.locator('.nav-indicator.nav-indicator-algo').waitFor({ state: 'attached', timeout: 800 });
    await target.click();
    await attached;
    await expect(page.locator('.nav-indicator.nav-indicator-algo')).toBeVisible();
  });
});

// ════════════════════════════════════════════════════════════════════════════
// Public layout (anonymous visitor)
// ════════════════════════════════════════════════════════════════════════════
test.describe('Navigation indicator — public layout', () => {
  test.describe.configure({ mode: 'serial' });

  test.beforeAll(async ({ browser }) => {
    await warmRoutes(browser, ['/about', '/market'], false, '.pub-nav-btn, .pub-hamburger');
  });

  test.beforeEach(async ({ page }) => {
    await mockNavApi(page);
    await page.goto('/about', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.pub-nav-btn:visible, .pub-hamburger:visible').first()).toBeVisible();
    await waitForHydration(page, '.pub-nav-btn, .pub-hamburger');
  });

  test('indicator appears and disappears on nav link click', async ({ page }) => {
    await clickAndAssertIndicator(page, await pubNavTarget(page, 'Market'), { clearMs: 3500 });
  });

  test('indicator uses the public variant (gold class)', async ({ page }) => {
    const target = await pubNavTarget(page, 'Market');
    const attached = page.locator('.nav-indicator.nav-indicator-pub').waitFor({ state: 'attached', timeout: 800 });
    await target.click();
    await attached;
  });
});

// ════════════════════════════════════════════════════════════════════════════
// SSOT / stale-code checks (static, relative paths, no browser needed)
// ════════════════════════════════════════════════════════════════════════════
test.describe('SSOT + stale-code checks (static)', () => {
  test('NavigationIndicator is the single source — no inline duplicates', () => {
    const algoLayout = readFileSync(ALGO_LAYOUT, 'utf8');
    const pubLayout = readFileSync(PUB_LAYOUT, 'utf8');

    // Both layouts must import NavigationIndicator.
    expect(algoLayout).toContain("import NavigationIndicator from '$lib/NavigationIndicator.svelte'");
    expect(pubLayout).toContain("import NavigationIndicator from '$lib/NavigationIndicator.svelte'");

    // Both layouts must use onNavigate + afterNavigate.
    for (const src of [algoLayout, pubLayout]) {
      expect(src).toContain('onNavigate');
      expect(src).toContain('afterNavigate');
      // Both bind the indicator ref and preload on hover.
      expect(src).toContain('bind:this={_navIndicator}');
      expect(src).toContain('preloadCode');
    }
  });

  test('NavigationIndicator component has both variant classes', () => {
    const src = readFileSync(INDICATOR, 'utf8');
    expect(src).toContain('nav-indicator-algo');
    expect(src).toContain('nav-indicator-pub');
    // Both start() and complete() must be exported.
    expect(src).toContain('export function start()');
    expect(src).toContain('export function complete()');
  });
});
