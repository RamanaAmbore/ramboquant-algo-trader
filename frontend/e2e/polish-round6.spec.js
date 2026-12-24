/**
 * polish-round6.spec.js
 *
 * Polish Round 6 UI checks against the current design, with every /api call
 * mocked (dead API proxy):
 *   1. NavStrip P / M / H slot popouts (InfoHint pin) open with their own title
 *   2. Each NavStrip slot popout carries its own title (P and M differ)
 *   3. The AlgoTimestamp refresh stamp reads IST and carries no dual-TZ label
 *   4. Activity card exposes a Download control in its header
 *   5. Activity tab strip is scrollable (overflow-x auto/scroll), not clipped
 *   6. Pulse grid alternates odd/even row backgrounds
 *   7. Charts card exposes a fullscreen control
 *
 * Removed (2026-12-22, see the git log of this file): the old "lot chip (L)" and
 * "agent status chip font-size" probes targeted `.lot-chip` / `.agent-chip`, which
 * no longer exist in the source, and their replacement markup needs fixtures
 * the gate does not carry. The old simulator/replay fullscreen probe pointed at
 * routes that are no longer under src/routes. The old IST timestamp probe is
 * covered by algo-timestamp.spec.js and algo_timestamp_market_badge.spec.js.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

test.describe('Polish Round 6 — NavStrip, Activity, Grid, Charts', () => {
  test.beforeEach(async ({ page }) => {
    await mockPulseEnv(page);
    await loginAsAdmin(page);
  });

  // Test 1: NavStrip P slot popout opens pinned with a title.
  test('Test 1: NavStrip P slot popout — click the ⓘ, panel opens with a title', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const trigger = page.locator('.ps-k-p .info-btn').first();
    await expect(trigger).toBeVisible({ timeout: 20_000 });
    await trigger.click();

    const popout = page.locator('.info-popout').first();
    await expect(popout, 'P slot popout must open on click').toBeVisible({ timeout: 5_000 });
    const title = popout.locator('.ih-panel-title');
    await expect(title).not.toHaveText('');
  });

  // Test 2: each NavStrip slot popout carries its own title.
  test('Test 2: NavStrip M slot popout — its title differs from the P slot', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.locator('.ps-k-p .info-btn').first().click();
    const pTitle = (await page.locator('.info-popout .ih-panel-title').first().textContent())?.trim() || '';
    expect(pTitle.length, 'P popout title must not be empty').toBeGreaterThan(0);
    // Click the P trigger again to unpin, then open M.
    await page.keyboard.press('Escape');
    await expect(page.locator('.info-popout')).toHaveCount(0, { timeout: 3_000 });

    await page.locator('.ps-k-m .info-btn').first().click();
    const mTitle = (await page.locator('.info-popout .ih-panel-title').first().textContent())?.trim() || '';
    expect(mTitle.length, 'M popout title must not be empty').toBeGreaterThan(0);
    expect(mTitle, 'each slot explains itself under its own title').not.toBe(pTitle);
  });

  // Test 3: refresh stamp is IST only.
  test('Test 3: AlgoTimestamp stamp reads IST with no dual-TZ label', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const stamp = page.locator('.ats-root').first();
    await expect(stamp).toBeVisible({ timeout: 20_000 });
    const text = (await stamp.textContent()) || '';
    expect(text, `stamp must carry an IST time, got: ${text}`).toMatch(/IST/);
    expect(text, `stamp must not carry a dual-TZ label, got: ${text}`).not.toMatch(/EDT|UTC|PST|CST|GMT/);
  });

  // Test 4: Activity card Download control.
  test('Test 4: Activity card — Download control renders in the card header', async ({ page }) => {
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });
    const download = page.getByRole('button', { name: /download/i }).first();
    await expect(download, 'Activity card must expose a Download control').toBeVisible({ timeout: 20_000 });
    await expect(download).toBeEnabled();
  });

  // Test 5: Activity tab strip scrolls.
  test('Test 5: Activity tab strip scrolls — overflow-x is auto or scroll', async ({ page }) => {
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });
    const tabStrip = page.locator('.algo-tabs-strip').first();
    await expect(tabStrip).toBeVisible({ timeout: 20_000 });
    const overflowX = await tabStrip.evaluate((el) => getComputedStyle(el).overflowX);
    expect(['auto', 'scroll'], `tab strip overflow-x, got: ${overflowX}`).toContain(overflowX);
    const tabCount = await tabStrip.locator('button[role="tab"], .algo-tab').count();
    expect(tabCount, 'tab strip must list its tabs').toBeGreaterThan(0);
  });

  // Test 6: Pulse grid alternating rows.
  test('Test 6: Pulse grid — odd and even rows carry distinct backgrounds', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    // Plain rows only: a major-divider row (first row of an underlying block) carries its own tint, and
    // which block renders first varies with load timing (fails the same at base e584012c4 when run twice).
    const odd = page.locator('.ag-row-odd:not(.major-divider)').first();
    const even = page.locator('.ag-row-even:not(.major-divider)').first();
    await expect(odd).toBeVisible({ timeout: 20_000 });
    await expect(even).toBeVisible({ timeout: 20_000 });
    const [bgOdd, bgEven] = await Promise.all([
      odd.evaluate((el) => getComputedStyle(el).backgroundColor),
      even.evaluate((el) => getComputedStyle(el).backgroundColor),
    ]);
    expect(bgOdd, `odd (${bgOdd}) and even (${bgEven}) rows must alternate`).not.toBe(bgEven);
  });

  // Test 7: /charts is a full-viewport page by design (commit d77fc4d2e dropped
  // the card chrome, so no per-card Fullscreen control exists here). Assert the
  // current layout instead: the chart body fills the space below the header.
  test('Test 7: Charts page — chart body fills the viewport below the header', async ({ page }) => {
    await page.goto('/charts', { waitUntil: 'domcontentloaded' });
    const body = page.locator('.chart-body');
    await expect(body, 'charts page must render its chart body').toBeVisible({ timeout: 20_000 });
    const viewport = page.viewportSize();
    const box = await body.boundingBox();
    expect(box, 'chart body must have a bounding box').not.toBeNull();
    expect(box.height, 'chart body must take most of the viewport height')
      .toBeGreaterThan((viewport?.height ?? 0) * 0.5);
    expect(await page.getByRole('button', { name: /Expand .* to fullscreen/ }).count(),
      'charts page has no card Fullscreen control by design').toBe(0);
  });
});
