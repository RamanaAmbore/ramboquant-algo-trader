/**
 * agent_cli_editor_suggestion_hover_description.spec.js — Sprint 11
 *
 * Sprint 11 added the hover/focus → description detail line under the
 * suggestion-pill row in AgentCliEditor.svelte (`_hoverLabel` /
 * `_hoverDesc`, `.agent-cli-suggest-desc`) but shipped with no
 * Playwright spec despite changing a `.svelte` file — closing that gap.
 *
 * Verified against the REAL current component (src/lib/command/
 * AgentCliEditor.svelte) rather than trusting the Sprint 11 design doc,
 * since Sprints 12-17 touched the same file repeatedly:
 *   - A suggestion pill (`.agent-cli-suggest-pill`) sets `_hoverLabel`
 *     on `mouseenter`/`focus`, clears it on `mouseleave`/`blur`.
 *   - `_hoverDesc` looks the label back up in the CURRENT
 *     `suggestResult.suggestions`/`descriptions` arrays (never a stale
 *     index) and is '' when the matched token has no backend-provided
 *     description.
 *   - `.agent-cli-suggest-desc` only renders `{#if _hoverDesc}` — no
 *     empty box for an undescribed token.
 *
 * Fully mocked (2026-12-17): the grammar catalog comes from
 * `fixtures/consoleCliCatalog.js`, whose `pnl` metric row carries a fixed
 * `PNL_DESCRIPTION`. The spec asserts that catalog string verbatim.
 * No live dev.ramboq.com call and no `networkidle` wait.
 *
 * Viewport: chromium-desktop only (CLI authoring is not a mobile-first
 * surface — matches every other AgentCliEditor-adjacent spec).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockConsoleCliCatalog, PNL_DESCRIPTION } from './fixtures/consoleCliCatalog.js';

test.use({ projects: ['chromium-desktop'] });

const TIMEOUT = 20_000;

/** @param {import('@playwright/test').Page} page */
async function mockConsolePage(page) {
  await mockMarketStatus(page);
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.route((url) => new URL(url).pathname === '/api/admin/execution/mode', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', allowed_modes: ['paper', 'live', 'shadow', 'sim', 'replay'], branch: 'dev' }),
    });
  });
  await page.route((url) => new URL(url).pathname === '/api/agents/', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
  });
  await mockConsoleCliCatalog(page);
}

/** Opens the Console tab and waits for the mocked catalog to land. */
async function gotoConsole(page) {
  const catalogLoaded = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/admin/grammar/tokens');
  await page.goto('/automation?tab=console', { waitUntil: 'domcontentloaded' });
  await catalogLoaded;
  await expect(page.locator('.agent-cli-textarea')).toBeVisible({ timeout: TIMEOUT });
}

test.describe('AgentCliEditor — suggestion hover/focus shows description (Sprint 11)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockConsolePage(page);
  });

  test('hovering the "pnl" suggestion pill shows its catalog description; mouseleave clears it', async ({ page }) => {
    await gotoConsole(page);

    const cliTextarea = page.locator('.agent-cli-textarea');
    await cliTextarea.click();
    // pressSequentially fires real keydown/keyup per character — the
    // textarea's own onkeyup={_updateCursor} needs this.
    await cliTextarea.pressSequentially('WHEN pn', { delay: 15 });

    const pnlPill = page.locator('[data-testid="agent-cli-dropdown-row"]', { hasText: 'pnl' }).first();
    await expect(pnlPill).toBeVisible({ timeout: TIMEOUT });

    // No description shown before hovering anything.
    await expect(page.locator('.agent-cli-suggest-desc')).toHaveCount(0);

    await pnlPill.hover();
    const descEl = page.locator('.agent-cli-suggest-desc');
    await expect(descEl).toBeVisible({ timeout: TIMEOUT });
    await expect(descEl).toHaveText(PNL_DESCRIPTION);

    // mouseleave (moving to the textarea, away from the pill) clears it.
    await cliTextarea.hover();
    await expect(page.locator('.agent-cli-suggest-desc')).toHaveCount(0);
  });

  test('arrow-key navigation shows the active suggestion description; textarea blur clears it', async ({ page }) => {
    await gotoConsole(page);

    const cliTextarea = page.locator('.agent-cli-textarea');
    await cliTextarea.click();
    await cliTextarea.pressSequentially('WHEN pn', { delay: 15 });

    const pnlPill = page.locator('[data-testid="agent-cli-dropdown-row"]', { hasText: 'pnl' }).first();
    await expect(pnlPill).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('.agent-cli-suggest-desc')).toHaveCount(0);

    // ArrowDown makes the first row active (keyboard path, no pointer involved).
    await cliTextarea.press('ArrowDown');
    const descEl = page.locator('.agent-cli-suggest-desc');
    await expect(descEl).toBeVisible({ timeout: TIMEOUT });
    await expect(descEl).toHaveText(PNL_DESCRIPTION);

    // ArrowUp clamps at the first row (never wraps), so the single active row
    // and its description stay put.
    await cliTextarea.press('ArrowUp');
    await expect(descEl).toHaveText(PNL_DESCRIPTION);

    // Blurring the textarea closes the dropdown and clears the description.
    await cliTextarea.blur();
    await expect(page.locator('.agent-cli-suggest-desc')).toHaveCount(0);
  });
});
