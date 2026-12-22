// Verify the AutomationTabs strip on the Automation workspace.
// The strip is an in-page AlgoTabs with two tabs — Console and Agents — and
// the active one carries aria-selected="true". Brackets / Agent Templates
// were folded into the Agents tab and their routes deleted (Sprint C, 2026-10),
// so there are no per-tab URLs to navigate between.
//
// Agent fire history is no longer a tab here; /automation/activity redirects
// to /activity?tab=agent (covered by the last test).

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const STRIP = '.aw-tabs-wrap [role="tab"]';
const ACTIVE = `${STRIP}[aria-selected="true"]`;

test.describe('automation workspace tabs', () => {
  test.use({ viewport: { width: 1366, height: 768 } });

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  test('strip shows exactly Console and Agents, with Agents active by default', async ({ page }) => {
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.aw-tabs-wrap [role="tablist"]', { state: 'visible', timeout: 15_000 });

    await expect(page.locator(STRIP)).toHaveCount(2);
    await expect(page.locator(STRIP)).toHaveText(['Console', 'Agents']);
    await expect(page.locator(ACTIVE)).toHaveCount(1);
    await expect(page.locator(ACTIVE)).toHaveText('Agents');
  });

  test('clicking a tab moves the active state between Console and Agents', async ({ page }) => {
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.aw-tabs-wrap [role="tablist"]', { state: 'visible', timeout: 15_000 });

    await page.locator(STRIP, { hasText: 'Console' }).click();
    await expect(page.locator(ACTIVE)).toHaveText('Console');

    await page.locator(STRIP, { hasText: 'Agents' }).click();
    await expect(page.locator(ACTIVE)).toHaveText('Agents');
  });

  test('/automation/activity redirects to /activity?tab=agent', async ({ page }) => {
    await page.goto('/automation/activity', { waitUntil: 'domcontentloaded' });
    await page.waitForURL(/\/activity\?.*tab=agent/);
    expect(new URL(page.url()).pathname).toBe('/activity');
  });
});
