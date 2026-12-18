/**
 * Canary: AgentFireModal migration to ModalShell.
 *
 * Verifies:
 * 1. Import tree integrity — pages that mount AgentFireModal (via AgentToast)
 *    render with no unexpected JS errors.
 * 2. Page smoke tests — automation, admin/execution and dashboard load and
 *    show their own rendered anchors.
 * 3. Mobile rendering — no horizontal page scroll at the project viewport.
 *
 * Fully mocked (2026-12-17): market status, the positions/quote book, the
 * grammar catalog and the agents list are fixtures, so the pages render the
 * same content at any hour. Waits are explicit element waits, not
 * networkidle. AgentFireModal itself is driven by live WebSocket events and
 * is covered by its own specs; this file is the import-tree and layout canary.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockConsoleCliCatalog } from './fixtures/consoleCliCatalog.js';

test.setTimeout(90_000);

/** @param {import('@playwright/test').Page} page */
async function mockSurfaces(page) {
  await mockPulseEnv(page, { marketOpen: true });
  await mockMarketStatus(page);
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
  await mockConsoleCliCatalog(page);
}

/** @param {import('@playwright/test').Page} page */
function collectErrors(page) {
  const errors = [];
  page.on('console', (msg) => { if (msg.type() === 'error') errors.push(msg.text()); });
  return errors;
}

async function horizontalScroll(page) {
  return page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
}

test.describe('AgentFireModal — import tree + page smoke', () => {
  test('automation page renders its agent-kind control with no unexpected errors', async ({ page }) => {
    const errors = collectErrors(page);
    await loginAsAdmin(page);
    await mockSurfaces(page);
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });

    await expect(page.getByRole('button', { name: 'Agent kind' })).toBeVisible({ timeout: 20_000 });

    // WebSocket and resource-load noise is unrelated to the modal migration.
    const relevant = errors.filter((e) => !e.includes('WebSocket') && !e.includes('ws://') && !e.includes('Failed to load resource'));
    expect(relevant).toHaveLength(0);
  });

  test('admin/execution page loads and stays on its own route', async ({ page }) => {
    await loginAsAdmin(page);
    await mockSurfaces(page);
    await page.goto('/admin/execution', { waitUntil: 'domcontentloaded' });

    await expect(page.locator('h1, h2, [role="heading"]').first()).toBeVisible({ timeout: 20_000 });
    await expect(page).toHaveURL(/\/admin\/execution/);
  });

  test('dashboard page loads and renders the Trend card', async ({ page }) => {
    await loginAsAdmin(page);
    await mockSurfaces(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    await expect(page.locator('.row1-col-chart').first()).toBeVisible({ timeout: 20_000 });
    await expect(page).toHaveURL(/\/dashboard/);
  });
});

test.describe('AgentFireModal — mobile rendering', () => {
  test('automation page renders without horizontal scroll at the project viewport', async ({ page }) => {
    await loginAsAdmin(page);
    await mockSurfaces(page);
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('button', { name: 'Agent kind' })).toBeVisible({ timeout: 20_000 });

    expect(await horizontalScroll(page)).toBe(false);
    await expect(page).toHaveURL(/\/automation/);
  });

  test('dashboard page renders without horizontal scroll at the project viewport', async ({ page }) => {
    await loginAsAdmin(page);
    await mockSurfaces(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.row1-col-chart').first()).toBeVisible({ timeout: 20_000 });

    expect(await horizontalScroll(page)).toBe(false);
    await expect(page).toHaveURL(/\/dashboard/);
  });
});
