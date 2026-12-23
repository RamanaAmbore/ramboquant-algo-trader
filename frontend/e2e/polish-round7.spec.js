/**
 * polish-round7.spec.js
 *
 * Polish Round 7 UI checks against the current design, every /api call mocked
 * (dead API proxy):
 *   1. Card control order — Search (filter), Download, Fullscreen, left to right
 *   2. AlgoTimestamp — wide viewports show "current | refresh"; narrow ones one stamp
 *   3. Activity Download — present on the Orders tab, absent on the News tab
 *   4. Chase aggressiveness control sits inside the symbol panel, not a card header
 *   5. Admin tokens table — zebra rows, one font size across rows
 *   6. /automation/activity shows the same tab strip as /activity
 *   7. NavStrip — P / M / H labels are the clickable triggers (no separate icon)
 *
 * Replaces the earlier probe version: its selectors (.card-button-group,
 * .ats-dual, a /simulator page, mobile toggles) matched nothing in the source,
 * so every test self-skipped. Each test now asserts the rendered result.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockWatchlistApi, PINNED_LIST } from './fixtures/watchlistMock.js';
import { mockOrderModalEnv } from './fixtures/groupA_orderModal.js';
import { mockGrammarCatalog } from './fixtures/grammarCatalogYaml.js';

test.describe('Polish Round 7 — controls, timestamps, activity, chase, tables, NavStrip', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  // Test 1: card control order.
  test('Test 1: card controls order — Search, Download, Fullscreen', async ({ page }) => {
    await mockPulseEnv(page);
    // Fullscreen shows only when the card content overflows; seed the pinned list.
    await mockWatchlistApi(page, {
      lists: [{
        ...PINNED_LIST,
        items: Array.from({ length: 40 }, (_, i) => ({ tradingsymbol: `R7SYM${String(i).padStart(2, '0')}`, exchange: 'NSE' })),
      }],
    });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const search = page.getByRole('button', { name: 'Toggle Pinned/Watchlist symbol filter' });
    const download = page.getByRole('button', { name: 'Download Pinned/Watchlist as CSV' });
    const fullscreen = page.getByRole('button', { name: 'Expand Pinned/Watchlist to fullscreen' });
    await expect(fullscreen).toBeVisible({ timeout: 20_000 });
    const [sx, dx, fx] = await Promise.all([search, download, fullscreen].map(async (l) => (await l.boundingBox())?.x ?? -1));
    expect(sx, 'Search must sit left of Download').toBeLessThan(dx);
    expect(dx, 'Download must sit left of Fullscreen').toBeLessThan(fx);
  });

  // Test 2: AlgoTimestamp format by viewport.
  test('Test 2: AlgoTimestamp — wide shows "current | refresh", narrow shows one stamp', async ({ page }) => {
    await mockPulseEnv(page, { marketOpen: true });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const stamp = page.locator('.ats-root').first();
    await expect(stamp).toBeVisible({ timeout: 20_000 });
    const width = page.viewportSize()?.width ?? 0;
    if (width >= 900) {
      // The refresh half appears only after a completed refresh cycle (RefreshButton
      // stamps lastRefreshAt on loading true->false while a segment is open).
      await page.getByRole('button', { name: /^Refresh / }).first().click();
      await expect.poll(async () => (await stamp.textContent()) || '',
        { message: 'wide stamp must show both times separated by |' }).toMatch(/\|/);
    } else {
      // innerText = rendered text: the other half is CSS-hidden (grid overlap) once a refresh has completed.
      const text = (await stamp.innerText()) || '';
      expect(text, `narrow stamp must show one time at a time, got: ${text}`).not.toMatch(/\|/);
    }
  });

  // Test 3: Activity Download presence per tab.
  test('Test 3: Activity download — present on Orders, absent on News', async ({ page }) => {
    await mockPulseEnv(page);
    await page.route(/\/api\/news\/?(\?.*)?$/, (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ items: [{ title: 'Headline', link: 'https://example.com/a', source: 'Wire', timestamp: '2026-12-22T03:00:00Z' }], refreshed_at: '2026-12-22T03:30:00Z' }),
    }));
    await page.goto('/activity', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.algo-tabs-strip').first();
    await expect(strip).toBeVisible({ timeout: 20_000 });

    await strip.getByText('Orders', { exact: true }).click();
    const download = page.getByRole('button', { name: /^Download/ }).first();
    await expect(download, 'Orders tab exposes Download').toBeVisible({ timeout: 10_000 });
    await expect(download).toBeEnabled();

    await strip.getByText('News', { exact: true }).click();
    await expect(page.getByRole('button', { name: /^Download/ }), 'News tab has no Download').toHaveCount(0);
  });

  // Test 4: chase aggressiveness control lives inside the symbol panel.
  test('Test 4: chase control — inside the symbol panel, not in a card header', async ({ page }) => {
    await mockOrderModalEnv(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.ag-root-wrapper').first()).toBeVisible({ timeout: 20_000 });
    await page.locator('.pha-order').first().click();
    const panel = page.locator('.canonical-modal-panel').first();
    await expect(panel).toBeVisible({ timeout: 8_000 });
    const chase = panel.locator('.oes-chase-cluster').first();
    await expect(chase, 'chase cluster renders inside the symbol panel').toBeVisible({ timeout: 8_000 });
    await expect(page.locator('.card-header .oes-chase-cluster'), 'no chase cluster in card headers').toHaveCount(0);
  });

  // Test 5: admin tokens table zebra + one font size.
  test('Test 5: admin tokens table — zebra rows with one font size', async ({ page }) => {
    await mockGrammarCatalog(page);
    await page.goto('/admin/tokens', { waitUntil: 'domcontentloaded' });
    const rows = page.locator('.algo-table tbody tr');
    await expect(rows.nth(1)).toBeVisible({ timeout: 20_000 });
    const [oddBg, evenBg] = await Promise.all([
      rows.nth(0).locator('td').first().evaluate((el) => getComputedStyle(el).backgroundColor),
      rows.nth(1).locator('td').first().evaluate((el) => getComputedStyle(el).backgroundColor),
    ]);
    expect(oddBg, `zebra rows must differ (${oddBg} vs ${evenBg})`).not.toBe(evenBg);
    const [fontA, fontB] = await Promise.all([
      rows.nth(0).locator('td').first().evaluate((el) => getComputedStyle(el).fontSize),
      rows.nth(1).locator('td').first().evaluate((el) => getComputedStyle(el).fontSize),
    ]);
    expect(fontA, 'rows share one font size').toBe(fontB);
  });

  // Test 6: /automation/activity shows the same tab strip as /activity.
  test('Test 6: /automation/activity shares the /activity tab strip', async ({ page }) => {
    await mockPulseEnv(page);
    const tabLabels = async (path) => {
      await page.goto(path, { waitUntil: 'domcontentloaded' });
      const strip = page.locator('.algo-tabs-strip').first();
      await expect(strip).toBeVisible({ timeout: 20_000 });
      return (await strip.locator('button').allTextContents()).map((t) => t.trim()).filter(Boolean);
    };
    const onActivity = await tabLabels('/activity');
    const onAutomation = await tabLabels('/automation/activity');
    expect(onAutomation, 'both surfaces list the same tabs').toEqual(onActivity);
  });

  // Test 7: NavStrip labels are the clickable triggers.
  test('Test 7: NavStrip P / M / H labels are clickable triggers', async ({ page }) => {
    await mockPulseEnv(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    for (const k of ['p', 'm', 'h']) {
      const trigger = page.locator(`.ps-k-${k} .info-btn`).first();
      await expect(trigger, `${k.toUpperCase()} label is a trigger`).toBeVisible({ timeout: 20_000 });
      await expect(trigger).toHaveText(k.toUpperCase());
      await trigger.click();
      await expect(page.locator('.info-popout').first(), `${k.toUpperCase()} opens its panel`).toBeVisible({ timeout: 5_000 });
      await page.keyboard.press('Escape');
      await expect(page.locator('.info-popout')).toHaveCount(0, { timeout: 3_000 });
    }
  });
});
