/**
 * /admin/mcp (Research) page — tabs, rail and the MCP bootstrap Settings tab,
 * rendered against mocked backend data (dead API proxy). The live round trip
 * that writes a research thread is in research_page_verify.live.spec.js.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { capsForRole } from '../src/lib/rbac.js';

test.describe('/admin/mcp Research page', () => {
  test.beforeEach(async ({ page }) => {
    await page.route(/\/api\/research\/(threads|drafts)(\?.*)?$/, (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify([]),
    }));
    await page.route(/\/api\/mcp\/audit(\?.*)?$/, (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], total: 0 }),
    }));
    await loginAsAdmin(page);
    // The MCP page is gated on view_research, granted to designated/trader/risk/demo
    // (rbac.js + backend/api/rbac.py), not to plain admin. Mock the designated role.
    await page.route('**/api/auth/whoami', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ role: 'designated', caps: capsForRole('designated') }),
    }));
  });

  test('page loads with the three tabs, rail and main pane', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto('/admin/mcp', { waitUntil: 'domcontentloaded' });

    await expect(page.locator('h1.page-title-chip')).toHaveText('MCP');

    const tabs = page.getByRole('tablist').getByRole('tab');
    await expect(tabs.filter({ hasText: 'Research' })).toBeVisible({ timeout: 15_000 });
    await expect(tabs.filter({ hasText: 'Drafts' })).toBeVisible();
    await expect(tabs.filter({ hasText: 'Settings' })).toBeVisible();

    await expect(page.locator('.lab-rail')).toBeVisible();
    await expect(page.locator('.lab-main')).toBeVisible();
  });

  test('Settings tab shows the mcp.json bootstrap snippet and the tool table', async ({ page }) => {
    await page.goto('/admin/mcp', { waitUntil: 'domcontentloaded' });
    await page.getByRole('tablist').getByRole('tab', { name: 'Settings', exact: true }).click();

    // Settings renders five lab-card articles: token mint, export, bootstrap, tool table, reference.
    await expect(page.locator('article.lab-card')).toHaveCount(5);

    const codeTexts = await page.locator('.code-block').allInnerTexts();
    expect(codeTexts.length).toBeGreaterThanOrEqual(2);
    const joined = codeTexts.join('\n');
    expect(joined).toMatch(/ramboq-research/);
    expect(joined).toMatch(/backend\.mcp\.kite_server/);
    expect(joined).toMatch(/RAMBOQ_TOKEN/);

    // The tool table lists the page's TOOLS constant (24 entries; the old count of 11 predates the expansion).
    await expect(page.locator('.tools-table tbody tr')).toHaveCount(24);
  });
});
