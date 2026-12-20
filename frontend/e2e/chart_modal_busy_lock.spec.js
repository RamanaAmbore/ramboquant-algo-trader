/**
 * chart_modal_busy_lock.spec.js
 *
 * ChartModal busy-lock (188086ce, current contract). The overlay is always
 * pointer-events:auto (a backdrop click closes the modal). While
 * ChartWorkspace's historical-bars fetch is in flight, the modal:
 *   - adds .cm-busy to .cm-overlay and .cm-modal (driven by the real
 *     bind:loading from ChartWorkspace, not an injected class)
 *   - makes .cm-modal.cm-busy .cm-body pointer-events:none, so the chart
 *     cannot be hovered, zoomed or re-triggered mid-fetch
 *   - keeps .cm-close pointer-events:auto and topmost
 *   - spins the refresh icon (.cm-refresh-icon-loading) and disables Refresh
 *
 * The modal is opened from a seeded NIFTY 50 watchlist row on /pulse
 * (row ⋯ → Chart). Historical bars and quotes are mocked
 * (fixtures/chartMocks.js); the refresh fetch is held open with a gated
 * route so the lock state is observed from a real in-flight request.
 *
 * Run:
 *   cd frontend && PLAYWRIGHT_BASE_URL=http://localhost:5174 \
 *   npx playwright test e2e/chart_modal_busy_lock.spec.js --project=chromium-desktop
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockChartApis, syntheticBars } from './fixtures/chartMocks.js';
import { mockWatchlistApi, PINNED_LIST } from './fixtures/watchlistMock.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

const OVERLAY = '.cm-overlay';
const MODAL = '.cm-modal';

test.describe('ChartModal busy-lock (188086ce)', () => {
  test.setTimeout(90_000);

  test.beforeEach(async ({ page }) => {
    await mockChartApis(page, { days: 400 });
    await mockWatchlistApi(page, {
      lists: [{ ...PINNED_LIST, items: [{ tradingsymbol: 'NIFTY 50', exchange: 'NSE' }] }],
    });
    await loginAsAdmin(page);
  });

  /** Open the ChartModal for NIFTY 50 from its /pulse watchlist row (row ⋯ → Chart). */
  async function openChartModal(page) {
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });
    const row = page.locator('.ag-row').filter({ hasText: 'NIFTY' }).first();
    await expect(row).toBeVisible({ timeout: 20_000 });
    await row.locator('.sym-actions').first().evaluate((el) => {
      el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
    });
    await page.locator('button.ctx-item:has-text("Chart"), [role="menuitem"]:has-text("Chart")')
      .first().click();
    await expect(page.locator(OVERLAY)).toBeVisible({ timeout: 20_000 });
    await expect(page.locator(`${MODAL} .cm-body`)).toBeVisible();
  }

  async function pointerEvents(locator) {
    return locator.evaluate((el) => getComputedStyle(el).pointerEvents);
  }

  test('resting state: overlay auto (backdrop closes), body auto, close auto', async ({ page }) => {
    await openChartModal(page);
    await expect(page.locator(OVERLAY)).not.toHaveClass(/cm-busy/);

    expect(await pointerEvents(page.locator(OVERLAY))).toBe('auto');
    expect(await pointerEvents(page.locator(`${MODAL} .cm-body`))).toBe('auto'); // chart hover/zoom works
    expect(await pointerEvents(page.locator('.cm-close'))).toBe('auto');         // × always clickable
  });

  test('busy state while a refresh fetch is in flight: body none, overlay and close auto', async ({ page }) => {
    await openChartModal(page);
    await expect(page.locator(OVERLAY)).not.toHaveClass(/cm-busy/);

    // Hold the refresh's historical fetch open so ChartWorkspace reports loading.
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    const bars = syntheticBars(400);
    await page.route('**/api/options/historical**', async (route) => {
      await gate;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ symbol: 'NIFTY 50', instrument_token: 1234, interval: 'day', bars, partial: false }),
      });
    });

    const refresh = page.locator('.cm-refresh-btn');
    await expect(refresh).toBeEnabled();
    await refresh.click();

    // Busy: the lock classes are applied by the real loading flag.
    await expect(page.locator(OVERLAY)).toHaveClass(/cm-busy/, { timeout: 5_000 });
    await expect(page.locator(MODAL)).toHaveClass(/cm-busy/);
    await expect(refresh).toBeDisabled();
    await expect(page.locator('.cm-refresh-icon-loading').first()).toBeVisible();

    expect(await pointerEvents(page.locator(OVERLAY))).toBe('auto');
    expect(await pointerEvents(page.locator(`${MODAL} .cm-body`))).toBe('none'); // chart inert
    expect(await pointerEvents(page.locator('.cm-close'))).toBe('auto');         // × still clickable

    // The × is the topmost element at its own centre, not the scrim.
    const topmostIsClose = await page.locator('.cm-close').first().evaluate((el) => {
      const r = el.getBoundingClientRect();
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return !!top && (top === el || el.contains(top));
    });
    expect(topmostIsClose).toBe(true);

    // Release the fetch: the lock clears and the chart is interactive again.
    release();
    await expect(page.locator(OVERLAY)).not.toHaveClass(/cm-busy/, { timeout: 10_000 });
    expect(await pointerEvents(page.locator(`${MODAL} .cm-body`))).toBe('auto');
  });
});
