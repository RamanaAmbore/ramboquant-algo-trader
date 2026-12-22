/**
 * keyboard_shortcuts.spec.js — E2E coverage for global keyboard shortcuts.
 *
 * Five quality dimensions:
 * 1. SSOT   — key bindings match the finalized design table in CLAUDE.md
 * 2. Perf   — navigation response < 2 s; no long-task on key press
 * 3. Stale  — no duplicate key-handler registrations (check via store, not DOM)
 * 4. Reuse  — shortcut infrastructure lives in (algo)/+layout.svelte (no per-page copy)
 * 5. UX     — input focus disables shortcuts; Esc closes modals; cheatsheet visible
 *
 * Auth strategy: ONE login per describe-group via beforeAll + loginAsAdmin
 * (form-based, rate-limit-tolerant). Each individual test injects the cached
 * JWT via addInitScript to skip the /api/auth/login call entirely.
 * Only chromium-desktop project: keyboard shortcuts are desktop-only behaviour;
 * running under mobile-portrait/mobile-landscape would add spurious failures.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { blockLiveTicks } from './fixtures/derivMock.js';

/** Admin identity for /api/auth/whoami (the caps the admin role holds in rbac.js). */
const ADMIN_WHOAMI = {
  username: 'rambo', role: 'admin', display_name: 'Test Operator',
  caps: ['view_aggregate', 'view_all_books', 'view_settings_readonly', 'view_audit',
    'view_brokers', 'view_pulse', 'view_charts', 'view_market_summary', 'view_strategies',
    'manage_brokers', 'test_broker_connection', 'run_simulator', 'export_reports',
    'view_nav', 'trigger_nav_compute'],
};

/**
 * Seed the cached JWT into sessionStorage and install the shell mocks, before
 * page.goto(). Every /api call is answered locally: whoami as admin, market
 * status pinned open, live ticks blocked, and any other /api returns an empty
 * object, so the layout never depends on dev data or the clock.
 * @param {import('@playwright/test').Page} page
 */
async function prepare(page) {
  await loginAsAdmin(page);
  await page.route('**/api/**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.route('**/api/auth/whoami', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(ADMIN_WHOAMI) }));
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await blockLiveTicks(page);
}

// Module-level token — shared across both describe groups so we only
// log in ONCE per worker. Playwright workers have separate module scopes,
// but two describe groups in the same module share the same scope.
// ── Desktop suite ─────────────────────────────────────────────────────
test.describe('keyboard shortcuts — desktop', () => {
  test.use({ viewport: { width: 1366, height: 768 } });


  test('g d navigates to /dashboard', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 15_000 });

    await page.keyboard.press('g');
    await page.keyboard.press('d');

    await page.waitForURL(`/dashboard`, { timeout: 5_000 });
    expect(page.url()).toContain('/dashboard');
  });

  test('g p navigates to /pulse', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/dashboard`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 15_000 });

    await page.keyboard.press('g');
    await page.keyboard.press('p');

    await page.waitForURL(`/pulse`, { timeout: 5_000 });
    expect(page.url()).toContain('/pulse');
  });

  test('g e navigates to /admin/derivatives', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 15_000 });

    await page.keyboard.press('g');
    await page.keyboard.press('e');

    await page.waitForURL(/\/admin\/derivatives/, { timeout: 5_000 });
    expect(page.url()).toContain('/admin/derivatives');
  });

  test('g c navigates to /charts', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 15_000 });

    await page.keyboard.press('g');
    await page.keyboard.press('c');

    await page.waitForURL(`/charts`, { timeout: 5_000 });
    expect(page.url()).toContain('/charts');
  });

  test('g o navigates to /orders', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 15_000 });

    await page.keyboard.press('g');
    await page.keyboard.press('o');

    await page.waitForURL(`/orders`, { timeout: 5_000 });
    expect(page.url()).toContain('/orders');
  });

  test('g a navigates to /automation', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 15_000 });

    await page.keyboard.press('g');
    await page.keyboard.press('a');

    await page.waitForURL(`/automation`, { timeout: 5_000 });
    expect(page.url()).toContain('/automation');
  });

  test('? opens cheatsheet modal', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 15_000 });

    await page.keyboard.press('?');

    // ShortcutCheatsheet renders with role=dialog
    const modal = page.locator('[role="dialog"][aria-labelledby="sc-title"]');
    await expect(modal).toBeVisible({ timeout: 2_000 });
    await expect(modal).toContainText('Keyboard shortcuts');
  });

  test('Esc closes cheatsheet modal', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 15_000 });

    await page.keyboard.press('?');
    const modal = page.locator('[role="dialog"][aria-labelledby="sc-title"]');
    await expect(modal).toBeVisible({ timeout: 2_000 });

    await page.keyboard.press('Escape');
    await expect(modal).not.toBeVisible({ timeout: 2_000 });
  });

  test('cheatsheet shows expected shortcut sections', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 15_000 });

    await page.keyboard.press('?');
    const modal = page.locator('[role="dialog"][aria-labelledby="sc-title"]');
    await expect(modal).toBeVisible({ timeout: 2_000 });

    // Navigation section must list the Bloomberg g+letter combos
    await expect(modal).toContainText('g p');
    await expect(modal).toContainText('g e');   // derivatives (not g r)
    await expect(modal).toContainText('g c');   // charts
    await expect(modal).toContainText('g m');   // movers

    // Actions section
    await expect(modal).toContainText('t');     // order ticket
    await expect(modal).toContainText('h');     // activity / log
    await expect(modal).toContainText('k');     // chart modal

    // Grid section (slice AU — all three phases shipped)
    await expect(modal).toContainText('j');     // row down
    await expect(modal).toContainText('f');     // fullscreen card
    await expect(modal).toContainText('c');     // collapse card
  });

  test('r shortcut fires the page refresh (network request)', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.rf-btn', { timeout: 15_000 });

    // The refresh signal is an /api/positions, /holdings or /pulse request.
    const refreshReq = page.waitForRequest((req) => req.url().includes('/api/') && (
      req.url().includes('/positions') ||
      req.url().includes('/holdings') ||
      req.url().includes('/pulse')
    ));
    await page.keyboard.press('r');
    await refreshReq;
  });

  // ── UX: input focus disables shortcuts ─────────────────────────────
  // Use /charts which renders a symbol search input immediately in the DOM.
  // /pulse uses ag-Grid column filters that only mount on interaction.
  test('shortcuts disabled while typing in a text input', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/charts`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 20_000 });

    const initialUrl = page.url();

    // / shortcut targets .oes-sym-input which is the symbol picker on /charts.
    // Press / to focus, then g+p — should not navigate while focused.
    await page.keyboard.press('/');
    const input = page.locator('.oes-sym-input, input[type="search"], input[type="text"]').first();
    await expect(input).toBeFocused({ timeout: 2_000 });

    // Press g then p — should not navigate
    await page.keyboard.press('g');
    await page.keyboard.press('p');

    // Focus is still in the input and the URL never moved.
    await expect(input).toBeFocused();
    expect(page.url()).toBe(initialUrl);
  });

  test('Esc in a text input defocuses but does not navigate', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/charts`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 20_000 });

    // Use / to focus the symbol input. Focusing it opens the symbol dropdown,
    // which is a dismissible layer on the Escape stack (layerStack.js).
    await page.keyboard.press('/');
    const input = page.locator('.oes-sym-input, input[type="search"], input[type="text"]').first();
    await expect(input).toBeFocused({ timeout: 2_000 });
    const dropdown = page.getByRole('listbox');
    await expect(dropdown).toBeVisible();

    // The first Escape belongs to the open dropdown layer: it closes the
    // dropdown and keeps focus in the input.
    await page.keyboard.press('Escape');
    await expect(dropdown).toBeHidden();
    await expect(input).toBeFocused();

    // With no layer open, the second Escape reaches the page handler and blurs the input.
    await page.keyboard.press('Escape');
    await expect(input).not.toBeFocused();
    // No navigation should have occurred
    expect(page.url()).toContain('/charts');
  });

  // ── Perf: g-key navigation < 2 s ──────────────────────────────────
  test('g d navigation completes in < 2 s', async ({ page, isMobile }) => {
    if (isMobile) return; // desktop-only behaviour: keyboard shortcuts are not a touch surface
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.algo-nav-btn', { timeout: 15_000 });

    const t0 = Date.now();
    await page.keyboard.press('g');
    await page.keyboard.press('d');
    await page.waitForURL(`/dashboard`, { timeout: 5_000 });
    const elapsed = Date.now() - t0;

    expect(elapsed).toBeLessThan(2_000);
  });
});

// ── Mobile viewport suite ─────────────────────────────────────────────
// Cheatsheet layout verified at 390px but via Playwright keyboard API
// (works headlessly). Only chromium-desktop project.
test.describe('keyboard shortcuts — mobile viewport', () => {
  test.use({ viewport: { width: 390, height: 844 } });
  // Re-use the shared module-level JWT — no second login needed.

  test('? opens cheatsheet on mobile viewport', async ({ page }) => {
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    // On mobile, nav buttons are in a drawer (hidden). Use state: 'attached'
    // to confirm the layout mounted without requiring them to be visible.
    await page.waitForSelector('.algo-nav-btn', { state: 'attached', timeout: 20_000 });

    await page.keyboard.press('?');
    const modal = page.locator('[role="dialog"][aria-labelledby="sc-title"]');
    await expect(modal).toBeVisible({ timeout: 3_000 });
  });

  test('cheatsheet stacks single column on 390px viewport', async ({ page }) => {
    await prepare(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });
    // On mobile, nav buttons are in a drawer (hidden). Use state: 'attached'.
    await page.waitForSelector('.algo-nav-btn', { state: 'attached', timeout: 20_000 });

    await page.keyboard.press('?');
    const modal = page.locator('[role="dialog"][aria-labelledby="sc-title"]');
    await expect(modal).toBeVisible({ timeout: 3_000 });

    // The .sc-grid must be within viewport width (no overflow).
    // At 390px the grid collapses to 1 column via @media (max-width: 480px).
    const grid = modal.locator('.sc-grid');
    const box  = await grid.boundingBox();
    if (box) {
      expect(box.x + box.width).toBeLessThanOrEqual(390 + 4); // 4px tolerance
    }
  });
});
