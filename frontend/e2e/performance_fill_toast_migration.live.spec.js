/**
 * /performance fill toast, WebSocket-timed cases (LIVE, excluded from the gate).
 *
 * Moved from performance_fill_toast_migration.spec.js. Both tests depend on the
 * exact timing of two injected `position_filled` frames and the 3000ms auto-dismiss.
 * Under the mocked socket the second frame's toast was not counted reliably, so
 * they are excluded from the gate until that timing is fixed (tracked as unresolved).
 * The book is the shared mocked performance fixture; only the socket is injected.
 */
import { test, expect } from '@playwright/test';
import { mockPerformanceData } from './fixtures/performanceMock.js';

const ACCOUNT = 'ZG0790';
const SYMBOL  = 'NIFTY26DEC25000CE';

/** Navigate to `/performance` (deterministic book) and resolve with the intercepted
 *  `/ws/performance` WebSocket route, so the test can push a synthetic `position_filled`.
 *  Rejects if the page never opens the socket, which fails the test rather than skipping it. */
async function _gotoAndWaitForPerfWs(page) {
  const connected = new Promise((resolve) => {
    page.routeWebSocket('**/ws/performance', (ws) => resolve(ws));
  });
  await mockPerformanceData(page);
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  return await Promise.race([
    connected,
    new Promise((_, reject) => setTimeout(() => reject(new Error('/ws/performance never connected')), 15_000)),
  ]);
}

test.describe('/performance fill toast — timing-dependent WebSocket cases (live)', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test('a second fill while the first toast is still showing stacks beside it, newest last', async ({ page }) => {
    const wsRoute = await _gotoAndWaitForPerfWs(page);


    wsRoute.send(JSON.stringify({
      event: 'position_filled', account: ACCOUNT, exchange: 'NFO',
      tradingsymbol: SYMBOL, qty: 5, fill_price: 455.0, ts: Date.now(), order_id: 'T9002',
    }));
    await expect(page.locator('.rbq-toast-container .rbq-toast-slot')).toHaveCount(1, { timeout: 3_000 });

    wsRoute.send(JSON.stringify({
      event: 'position_filled', account: ACCOUNT, exchange: 'NFO',
      tradingsymbol: SYMBOL, qty: 3, fill_price: 456.0, ts: Date.now(), order_id: 'T9003',
    }));

    // Desktop stacks every fill toast up to toastStore's MAX_TOASTS (ToastContainer
    // documents this); only the mobile burst cap hides older ones. Both fills show.
    await expect(page.locator('.rbq-toast-container .rbq-toast-slot')).toHaveCount(2);
    const slot = page.locator('.rbq-toast-container .rbq-toast-slot .rbq-toast', { hasText: /Filled:.*BUY.*3.*NIFTY26DEC25000CE/ });
    await expect(slot).toHaveCount(1);
  });
});

test.describe('(5b) /performance fill toast — still respects the mobile burst-cap (92ef1c5a) @mobile-only', () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test('a fill toast pushed from PerformancePage counts toward the mobile 2-visible cap, not a parallel toast system', async ({ page }) => {
    const wsRoute = await _gotoAndWaitForPerfWs(page);


    // One real fill toast via the WS path PerformancePage actually uses.
    wsRoute.send(JSON.stringify({
      event: 'position_filled', account: ACCOUNT, exchange: 'NFO',
      tradingsymbol: SYMBOL, qty: 5, fill_price: 455.0, ts: Date.now(), order_id: 'T9004',
    }));
    await expect(page.locator('.rbq-toast-slot')).toHaveCount(1, { timeout: 3_000 });

    // Push 4 more sticky toasts via the dev-only window hook (this
    // layout's own copy of the (algo) layout's hook — see
    // (public)/+layout.svelte) so the stack hits 5 total, above the
    // MOBILE_VISIBLE=2 cap.
    await page.waitForFunction(() => !!(/** @type {any} */ (window).__stores?.toast), { timeout: 10_000 });
    await page.evaluate(() => {
      const t = /** @type {any} */ (window).__stores.toast;
      for (let i = 0; i < 4; i++) t.warning(`Synthetic burst #${i + 1}`, { timeoutMs: 0 });
    });

    await expect(page.locator('.rbq-toast-slot')).toHaveCount(5);
    // Only MOBILE_VISIBLE (2) actually render at full height — the fill
    // toast is capped exactly like any other toast, proving it went
    // through the one real ToastContainer cap, not a separate system.
    const visibleCards = page.locator('.rbq-toast-slot:not(.rbq-toast-overflow) .rbq-toast');
    await expect(visibleCards).toHaveCount(2);
    await expect(page.locator('.rbq-toast-overflow-chip')).toHaveText('+3 more');
  });
});
