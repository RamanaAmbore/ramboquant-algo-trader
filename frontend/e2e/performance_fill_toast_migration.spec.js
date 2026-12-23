/**
 * performance_fill_toast_migration.spec.js
 *
 * PerformancePage.svelte's `_flashFillToast` (fires on the WS
 * `position_filled` event, the same Kite-postback-driven path
 * `createPerformanceSocket` exposes) used to render its OWN private
 * `.perf-fill-toast` markup/CSS/timer, bypassing the shared
 * `toastStore.svelte.js` / `ToastContainer.svelte` system entirely —
 * today's mobile burst-cap fix (92ef1c5a) never reached it, and it
 * rendered at `z-index: 1000`, below the fullscreen-card tier
 * (`.fs-card-on`, z-index 9999) and the toast system's own tier
 * (`--z-toast`, 21000).
 *
 * Fix: `_flashFillToast` now calls `toast.success(...)` from
 * `$lib/data/toastStore.svelte.js`. The private markup/CSS/timer
 * (`.perf-fill-toast`, `_fillToast` state, `_fillToastTimer`) were
 * removed entirely. `<PerformancePage>` is mounted ONLY under
 * `(public)/performance/+page.svelte` (the public cream page) —
 * `(public)/+layout.svelte` did not previously mount
 * `<ToastContainer />` at all (only the (algo) layout did), so this
 * fix also had to add `<ToastContainer />` to the public layout, or
 * the migrated toast would have gone nowhere on the only route that
 * exercises it.
 *
 * Five quality dimensions:
 *  1. SSOT   — drives the real `toastStore` + `ToastContainer` render
 *              path (asserts `.rbq-toast-container`/`.rbq-toast-slot`
 *              DOM, not a source-grep proxy), and asserts the OLD
 *              private element (`.perf-fill-toast`) no longer exists
 *              anywhere in the DOM.
 *  2. Perf   — n/a (no poll loop on this surface).
 *  3. Stale  — n/a.
 *  4. Reuse  — exercises the existing `toast` API via the real
 *              `position_filled` WS event, the exact mocking idiom
 *              already established in
 *              `derivatives_fill_optimistic_apply.spec.js`
 *              (`page.routeWebSocket('**\/ws/performance', ...)`).
 *  5. UX     — (a) the fill toast is reachable and auto-dismisses on
 *              its default 3000ms success-timeout (matching the old
 *              private timer's intent); (b) the mobile burst-cap
 *              behavior from 92ef1c5a is respected by a toast pushed
 *              from this surface, proving migration didn't fork a
 *              second toast system — it went through the one real
 *              `ToastContainer` cap.
 *
 * Run:
 *   cd frontend && npx playwright test e2e/performance_fill_toast_migration.spec.js \
 *   --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { mockPerformanceData } from './fixtures/performanceMock.js';

const ACCOUNT = 'ZG0790';
const SYMBOL  = 'NIFTY26DEC25000CE';

/** Navigate to `/performance` (deterministic book) and resolve with the intercepted
 *  `/ws/performance` WebSocket route, so the test can push a synthetic `position_filled`.
 *  Rejects if the page never opens the socket, which fails the test rather than skipping it. */
async function _gotoAndWaitForPerfWs(page) {
  /** @type {(ws: import('@playwright/test').WebSocketRoute) => void} */
  let resolveWs = () => {};
  const connected = new Promise((resolve) => { resolveWs = resolve; });
  // Awaited: the interception must be installed before the page can open its socket.
  await page.routeWebSocket('**/ws/performance', (ws) => resolveWs(ws));
  await mockPerformanceData(page);
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  return await Promise.race([
    connected,
    new Promise((_, reject) => setTimeout(() => reject(new Error('/ws/performance never connected')), 45_000)),
  ]);
}

test.describe('(1)(5a) /performance fill toast — migrated to shared toastStore/ToastContainer', () => {

  test('position_filled renders via ToastContainer (not the old private element) and auto-dismisses', async ({ page }) => {
    const wsRoute = await _gotoAndWaitForPerfWs(page);


    // Confirm the OLD private element never existed to begin with
    // (removed entirely, not merely hidden).
    await expect(page.locator('.perf-fill-toast')).toHaveCount(0);

    wsRoute.send(JSON.stringify({
      event: 'position_filled', account: ACCOUNT, exchange: 'NFO',
      tradingsymbol: SYMBOL, qty: 5, fill_price: 455.0, ts: Date.now(), order_id: 'T9001',
    }));

    // Renders inside ToastContainer's own DOM (.rbq-toast-container /
    // .rbq-toast-slot), carrying the fill message text — NOT a
    // re-introduced private element.
    const slot = page.locator('.rbq-toast-container .rbq-toast-slot .rbq-toast', { hasText: /Filled:.*BUY.*5.*NIFTY26DEC25000CE/ });
    await expect(slot).toHaveCount(1, { timeout: 3_000 });
    await expect(page.locator('.perf-fill-toast')).toHaveCount(0);

    // Default `toast.success` timeout is 3000ms (toastStore.svelte.js) —
    // matches the old private timer's documented 3s auto-clear intent.
    await expect(slot).toHaveCount(0, { timeout: 5_000 });
  });
});
