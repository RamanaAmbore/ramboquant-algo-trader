/**
 * Audience-routing visual checks — local server, mocked APIs.
 *
 * Covers the current audience split:
 *   - Anonymous public home (/)            → hero, trust strip, Y-fork, terms chips
 *   - Anonymous on the prod (main) branch  → /dashboard shows the demo banner
 *   - Anonymous on any non-main branch     → /dashboard routes to /signin
 *   - /showcase (About cards + facts strip) → 6 facts, 15 cards, CCAP third in credentials
 *   - /admin/tokens as demo                → read-only, no write controls
 *   - /performance                         → strategy strip + ag-Grid root
 *
 * The demo/branch decision comes from GET /api/charts/paper-status (`branch`),
 * so every spec here mocks that endpoint and the other /api calls the pages
 * make. No live backend, no production host, no credentials.
 *
 * Run with:
 *   cd frontend && npx playwright test e2e/audience_routing_visual.spec.js
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { CREDENTIALS, stripChipsText, credentialsFullText } from '../src/lib/data/authorProfile.js';

// Registry-derived About facts (scripts/generate_platform_facts.py).
const FACTS = JSON.parse(readFileSync(
  new URL('../src/lib/generated/platformFacts.json', import.meta.url).pathname, 'utf8'));

const STRATEGY_HERO = 'Long-term stock investments paired with a toolkit of algo-executed options strategies';
const PAPER_STATUS = (branch) => ({
  branch,
  enabled: false,
  paper_trading_mode: true,
  effective_mode: 'paper',
  shadow_mode: false,
  open_order_count: 0,
});

/**
 * Mock every /api call an anonymous visitor's pages make. Unlisted endpoints
 * answer 404 (the app treats 404 as "feature absent" and renders its empty state).
 * @param {import('@playwright/test').Page} page
 * @param {{ branch?: string }} [opts]
 */
async function mockAudienceApi(page, opts = {}) {
  const branch = opts.branch ?? 'main';
  // Live-ticker sockets (ws://…/ws/algo, /ws/performance) are held open by the
  // page but never answered, so no socket reaches a live host.
  await page.routeWebSocket(/\/ws\//, () => {});
  await page.route('**/api/**', (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname.endsWith('/api/charts/paper-status')) {
      return route.fulfill({ status: 200, json: PAPER_STATUS(branch) });
    }
    if (pathname.endsWith('/api/admin/grammar/tokens')) {
      return route.fulfill({ status: 200, json: [] });
    }
    return route.fulfill({ status: 404, json: { detail: 'not mocked' } });
  });
}

/** Collect uncaught page errors and console errors for one test. */
function trackErrors(page) {
  const errors = [];
  page.on('console', (msg) => {
    // Failed network loads of mocked 404s are expected; app-level errors are not.
    if (msg.type() === 'error' && !/Failed to load resource/i.test(msg.text())) {
      errors.push({ url: page.url(), text: msg.text() });
    }
  });
  page.on('pageerror', (err) => errors.push({ url: page.url(), text: `UNCAUGHT: ${err.message}` }));
  return errors;
}

test.describe('Audience-routing redesign', () => {

  // ── 1 — Anonymous public home ─────────────────────────────────────

  test('1 · Anonymous home page — hero, trust strip, Y-fork, terms chips, public nav', async ({ page }, testInfo) => {
    await mockAudienceApi(page);
    await page.goto('/', { waitUntil: 'domcontentloaded' });

    // 1a — Hero paragraph contains the strategy framing
    await expect(page.getByText(STRATEGY_HERO, { exact: false })).toBeVisible();

    // 1b — Trust strip: 22% XIRR, 25+ years, credentials chip row
    await expect(page.getByText('22%', { exact: false }).first()).toBeVisible();
    await expect(page.getByText('25+', { exact: false }).first()).toBeVisible();
    await expect(page.locator('.trust-creds')).toHaveText(stripChipsText());
    // CCAP is the third credential (authorProfile.js CREDENTIALS order is a contract).
    expect(CREDENTIALS[2].chip).toBe('CCAP');
    await expect(page.getByText('Registered entity', { exact: false })).toHaveCount(0);
    await expect(page.getByText(/ACU-5195/i)).toHaveCount(0);

    // 1c — Two Y-fork cards: partnership and the terminal
    await expect(page.getByRole('heading', { name: 'Partner with us' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Explore Rambo Terminal' })).toBeVisible();

    // 1d — Partnership Terms chips
    await expect(page.getByText('₹10 lakh').first()).toBeVisible();
    await expect(page.getByText('Stocks + options overlay').first()).toBeVisible();

    // 1e — Public navbar: the five public links, and no legacy demo label.
    // Desktop shows the inline nav; mobile folds the same links into the hamburger menu.
    const labels = ['About', 'Market', 'Performance', 'FAQ', 'Contact'];
    if (testInfo.project.name === 'chromium-desktop') {
      const nav = page.getByRole('navigation', { name: 'Main navigation' });
      for (const label of labels) {
        await expect(nav.getByRole('link', { name: label })).toBeVisible();
      }
    } else {
      // The drawer toggle needs the layout hydrated; wait for Svelte's dev stamp on it.
      await page.waitForFunction(() => {
        const el = document.querySelector('button.pub-hamburger');
        return !!el && Object.keys(el).some((k) => k.startsWith('__svelte'));
      }, null, { timeout: 15_000 });
      await page.locator('button.pub-hamburger').first().click();
      for (const label of labels) {
        await expect(page.locator('a.pub-mobile-item', { hasText: label }).first()).toBeVisible();
      }
    }
    await expect(page.getByText(/Algo Site Demo/i)).toHaveCount(0);

    await page.screenshot({ path: testInfo.outputPath('home-anon.png'), fullPage: true });
  });

  // ── 2–3 — Demo mode on the main branch ─────────────────────────────

  test('2 · Dashboard demo mode — demo banner renders for anonymous on main', async ({ page }, testInfo) => {
    const errors = trackErrors(page);
    await mockAudienceApi(page, { branch: 'main' });

    const paperStatus = page.waitForResponse((r) => r.url().includes('/api/charts/paper-status'));
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await paperStatus;

    const demoBanner = page.getByRole('status').filter({ hasText: 'Demo mode' });
    await expect(demoBanner).toBeVisible();
    await expect(demoBanner).toContainText('live market data');
    await expect(demoBanner).toContainText('paper trades only');
    await expect(demoBanner).toContainText('no real orders');
    await expect(demoBanner.getByRole('button', { name: 'Dismiss' })).toBeVisible();

    await page.screenshot({ path: testInfo.outputPath('dashboard-demo.png') });
    expect(errors, JSON.stringify(errors, null, 2)).toEqual([]);
  });

  test('2b · Anonymous on a non-main branch is routed to /signin', async ({ page }) => {
    await mockAudienceApi(page, { branch: 'dev' });

    const paperStatus = page.waitForResponse((r) => r.url().includes('/api/charts/paper-status'));
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await paperStatus;

    await expect(page).toHaveURL(/\/signin/);
    await expect(page.getByRole('status').filter({ hasText: 'Demo mode' })).toHaveCount(0);
  });

  test('3 · /showcase — hero toolkit text, 6 fact chips, 15 section cards, credentials', async ({ page }) => {
    await mockAudienceApi(page, { branch: 'main' });
    await page.goto('/showcase', { waitUntil: 'domcontentloaded' });

    // 3a — Hero paragraph mentions the options strategy toolkit
    const heroTag = page.locator('.show-tag');
    await expect(heroTag).toBeVisible();
    await expect(heroTag).toContainText('covered calls');
    await expect(heroTag).toContainText('cash-secured puts');
    await expect(heroTag).toContainText('vertical');

    // 3b — 6 fact chips; key values come from the registry mirror
    await expect(page.locator('.show-fact')).toHaveCount(6);
    await expect(page.locator('.show-fact-val').filter({ hasText: new RegExp(`^${FACTS.executionModes.count}$`) }).first()).toBeVisible();
    await expect(page.locator('.show-fact-val').filter({ hasText: new RegExp(`^${FACTS.mcpTools.total}$`) }).first()).toBeVisible();

    // 3c — 14 topic sections + the "Built to be safe" card = 15 cards
    await expect(page.locator('.show-card')).toHaveCount(15);
    await expect(page.locator('.show-card.show-safe')).toHaveCount(1);

    // 3d — Full credentials line, CCAP third
    await expect(page.locator('.show-attr-creds')).toHaveText(credentialsFullText());
    const creds = credentialsFullText().split(' · ');
    expect(creds[2]).toBe(CREDENTIALS[2].full);
    expect(creds[2]).toContain('CCAP');

    await page.screenshot({ path: test.info().outputPath('showcase.png'), fullPage: true });
  });

  test('3.1 · /showcase contact buttons have a visible border', async ({ page }) => {
    await mockAudienceApi(page, { branch: 'main' });
    await page.goto('/showcase', { waitUntil: 'domcontentloaded' });

    const contactButtons = page.locator('.show-contact-btn');
    await expect(contactButtons).toHaveCount(5);

    const borderColor = await contactButtons.first().evaluate((el) => getComputedStyle(el).borderColor);
    expect(borderColor).toBeTruthy();
    expect(borderColor).not.toMatch(/rgba\s*\(\s*0\s*,\s*0\s*,\s*0\s*,\s*0\s*\)/);
    expect(borderColor.toLowerCase()).not.toBe('transparent');
  });

  // ── 4 — Demo read-only admin page ──────────────────────────────────

  test('4 · /admin/tokens in demo — read-only banner, no write buttons, tab strip renders', async ({ page }, testInfo) => {
    await mockAudienceApi(page, { branch: 'main' });
    const paperStatus = page.waitForResponse((r) => r.url().includes('/api/charts/paper-status'));
    await page.goto('/admin/tokens', { waitUntil: 'domcontentloaded' });
    await paperStatus;

    // 4a — "Read-only in demo." notice
    await expect(page.getByText(/Read-only in demo/i).first()).toBeVisible();

    // 4b — No "+ New token" write action in demo
    await expect(page.getByRole('button', { name: /New token|\+ New/ })).toHaveCount(0);

    // 4c — No "Reload registry" button in demo
    await expect(page.getByRole('button', { name: /Reload registry/i })).toHaveCount(0);

    // 4d — Condition / Notify / Action tab strip renders
    await expect(page.getByText('Condition', { exact: false }).first()).toBeVisible();
    await expect(page.getByText('Notify', { exact: false }).first()).toBeVisible();
    await expect(page.getByText('Action', { exact: false }).first()).toBeVisible();

    await page.screenshot({ path: testInfo.outputPath('tokens-demo.png') });
  });

  // ── 5 — /performance strategy strip ────────────────────────────────

  test('5 · /performance — strategy strip and grid root render', async ({ page }, testInfo) => {
    await mockAudienceApi(page, { branch: 'main' });
    await page.goto('/performance', { waitUntil: 'domcontentloaded' });

    // 5a — Strategy strip text (PerformancePage.svelte .perf-strategy-val)
    await expect(page.getByText('Long stocks + algo-executed derivatives overlay').first()).toBeVisible();

    // 5b — ag-Grid root renders (holdings or positions grid)
    await expect(page.locator('.ag-root, .ag-root-wrapper').first()).toBeVisible();

    await page.screenshot({ path: testInfo.outputPath('performance.png') });
  });

  // ── 6 — Console error summary ──────────────────────────────────────

  test('6 · Console error summary (cross-page)', async ({ page }) => {
    const errors = trackErrors(page);
    await mockAudienceApi(page, { branch: 'main' });

    for (const path of ['/', '/performance', '/dashboard']) {
      await page.goto(path, { waitUntil: 'domcontentloaded' });
      await expect(page.locator('body')).toBeVisible();
    }

    expect(errors, `Unexpected console errors:\n${JSON.stringify(errors, null, 2)}`).toEqual([]);
  });
});
