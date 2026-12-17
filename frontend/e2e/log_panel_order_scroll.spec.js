/**
 * log_panel_order_scroll.spec.js
 *
 * LogPanel.svelte's Order tab was not scrollable (operator report,
 * 2026-09-30).
 *
 * Root cause: the Order tab renders its rows inside a NESTED
 * `.log-panel.log-rows` div (no `{heightClass}` passed to it, unlike
 * every other tab) sitting inside the real, bounded scroll container
 * `.lp-order-scroll`. The shared global rule `.log-panel.log-rows {
 * overflow-y: auto; overscroll-behavior: contain; }` still applied to
 * that inner div even though it never actually overflows itself (it's a
 * plain block sized to fit its own content — scrollHeight always equals
 * clientHeight). Chromium's touch-scroll hit-testing picked that inner,
 * non-overflowing element as the scroll target (nearest CSS
 * overflow:auto ancestor to the touch point), and its own
 * `overscroll-behavior: contain` then blocked the unused scroll delta
 * from chaining up to `.lp-order-scroll` — the one level out that
 * genuinely has more content than height. Net effect: a real touch
 * swipe over the Order tab did nothing at all (list didn't scroll, page
 * didn't scroll either) — even though naive checks (scrollHeight >
 * clientHeight, overflow-y: auto present) looked completely correct.
 * Programmatic `el.scrollTop = x` writes also looked fine, which is why
 * this needed a genuine synthesized touch gesture (CDP
 * Input.synthesizeScrollGesture, same technique
 * position_strip_heartbeat_and_mobile_overflow.spec.js uses for its
 * "container scrolls, not the page" assertion) to actually reproduce.
 *
 * Fix (`frontend/src/lib/LogPanel.svelte`): `.lp-order-scroll
 * .log-panel.log-rows` now overrides the inherited overflow/overscroll
 * rules (`overflow-y: visible; overscroll-behavior: auto;`) so
 * `.lp-order-scroll` is the only scroll container Chromium considers
 * for that tab — matching how every other LogPanel tab is a single,
 * directly-bounded-and-scrolling element.
 *
 * Verified across all three real mount points (ActivityLogModal via the
 * `h` shortcut, the dashboard card, and the standalone /activity page)
 * on a 390×780 mobile viewport — the size class CLAUDE.md calls out for
 * mobile-first cell layout.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const MOBILE_VIEWPORT = { width: 390, height: 780 };

/** IST wall-clock string (YYYY-MM-DDTHH:MM:SS, no offset) — the backend's shape. */
function istWallClock(epochMs) {
  return new Date(epochMs + 5.5 * 60 * 60 * 1000).toISOString().slice(0, 19);
}

function bigOrders(n) {
  const rows = [];
  for (let i = 0; i < n; i++) {
    rows.push({
      order_id: `ORD${1000 + i}`,
      tradingsymbol: 'NIFTY26JUN25000CE',
      exchange: 'NFO',
      transaction_type: i % 2 === 0 ? 'BUY' : 'SELL',
      quantity: 50,
      status: 'COMPLETE',
      // Backend order_timestamp is IST wall-clock with no offset (LogPanel's
      // _applyDateFilter reads its first 10 chars as the IST date). A UTC ISO
      // string would put the row on yesterday's date between 00:00 and 05:30
      // IST, and the "today" filter would drop every terminal row.
      order_timestamp: istWallClock(Date.now() - i * 1_000),
      average_price: 210.25,
      // LogPanel gates order rows on executionMode when gateByMode is
      // active. Boot mode on localhost defaults to 'idle' until the
      // layout's first /admin/execution/mode poll "upgrades" it (see
      // mockExecutionMode below, which mocks that poll to 'paper') — the
      // fixture rows must carry the SAME mode the app will actually be
      // running in by the time the poll lands, or the (unrelated) gating
      // filter zeroes the list out before the scroll bug can even be
      // exercised.
      mode: 'paper',
    });
  }
  return rows;
}

/** Mocks the /admin/execution/mode poll the (algo) layout fires on
 *  mount — without this, boot mode stays 'idle' (the localhost
 *  default) regardless of what the order-row fixtures claim. */
async function mockExecutionMode(page) {
  await page.route('**/api/admin/execution/mode', (route) =>
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', allowed_modes: ['paper', 'live', 'shadow', 'sim', 'replay'], branch: 'dev' }),
    })
  );
}

async function mockOrdersFeed(page) {
  // Catch-all FIRST (lowest priority): every API this spec does not mock resolves to an empty
  // 200 so no live backend traffic re-lays out the dashboard cards mid-gesture.
  await page.route('**/api/**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], items: [], summary: [] }) }));
  await mockExecutionMode(page);
  await page.route('**/api/orders/', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: bigOrders(120) }) })
  );
  await page.route('**/api/orders/algo/recent**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) })
  );
  await page.route('**/api/orders/events/recent**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) })
  );
}

/** Real touch swipe over `.lp-order-scroll`'s centre; returns before/after
 *  scrollTop of the list AND window.scrollY, so a test can assert BOTH
 *  that the list moved and that the page never did. */
async function touchSwipeOrderList(page, { yDistance = -300 } = {}) {
  // Wait for the mocked rows to paint before measuring, so the list has
  // real overflow to scroll and the start position is settled.
  await expect(page.locator('.lp-order-scroll .log-row').first()).toBeVisible();
  // The dashboard card re-lays out while sibling cards load, so the gesture target can move
  // between measuring the box and sending the swipe ("Position out of bounds" / no scroll).
  // Measure until the box is unchanged across two animation frames.
  // On the dashboard the card sits below the fold at phone height; bring it on screen first so
  // the gesture's target point is inside the viewport.
  await page.locator('.lp-order-scroll').scrollIntoViewIfNeeded();
  const frames = () => page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(null)))));
  let box = await page.locator('.lp-order-scroll').boundingBox();
  let stableReads = 0;
  let lastScrollY = -1;
  for (let i = 0; i < 60 && stableReads < 3; i += 1) {
    await frames();
    const next = await page.locator('.lp-order-scroll').boundingBox();
    const sy = await page.evaluate(() => window.scrollY);
    const same = !!box && !!next && box.x === next.x && box.y === next.y && box.width === next.width && box.height === next.height && sy === lastScrollY;
    stableReads = same ? stableReads + 1 : 0;
    box = next;
    lastScrollY = sy;
  }
  const vp = page.viewportSize() ?? { width: 390, height: 844 };
  const cdp = await page.context().newCDPSession(page);
  const before = await page.evaluate(() => ({
    listTop: document.querySelector('.lp-order-scroll')?.scrollTop ?? null,
    pageY: window.scrollY,
  }));
  await cdp.send('Input.synthesizeScrollGesture', {
    // Centre of the part of the list that is actually on screen.
    x: box.x + box.width / 2,
    y: (Math.max(box.y, 0) + Math.min(box.y + box.height, vp.height)) / 2,
    xDistance: 0,
    yDistance,
    gestureSourceType: 'touch',
    speed: 800,
  });
  await page.waitForTimeout(600);
  const after = await page.evaluate(() => ({
    listTop: document.querySelector('.lp-order-scroll')?.scrollTop ?? null,
    pageY: window.scrollY,
  }));
  return { before, after };
}

test.describe('LogPanel Order tab — scrolls on real touch input, not the page', () => {
  test.use({ viewport: MOBILE_VIEWPORT, isMobile: true, hasTouch: true });

  test('.lp-order-scroll is a bounded, auto-overflow container with real overflow content', async ({ page }) => {
    await loginAsAdmin(page);
    await mockOrdersFeed(page);
    await page.goto('/activity?tab=order', { waitUntil: 'domcontentloaded' });
    const list = page.locator('.lp-order-scroll');
    await expect(list).toBeVisible();

    const box = await page.evaluate(() => {
      const el = document.querySelector('.lp-order-scroll');
      const cs = getComputedStyle(el);
      return {
        overflowY: cs.overflowY,
        clientHeight: el.clientHeight,
        scrollHeight: el.scrollHeight,
      };
    });
    expect(box.overflowY).toBe('auto');
    // Precondition: content genuinely exceeds the box — otherwise the
    // rest of this suite would be vacuous.
    expect(box.scrollHeight).toBeGreaterThan(box.clientHeight);
  });

  test('/activity page: touch swipe scrolls the list, not the document', async ({ page }) => {
    await loginAsAdmin(page);
    await mockOrdersFeed(page);
    await page.goto('/activity?tab=order', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.lp-order-scroll')).toBeVisible();

    const { before, after } = await touchSwipeOrderList(page);
    expect(before.listTop).toBe(0);
    expect(after.listTop, 'order list did not scroll on a real touch swipe').toBeGreaterThan(0);
    expect(after.pageY, 'the page moved instead of (or in addition to) the internal list')
      .toBe(before.pageY);
  });

  test('dashboard card: touch swipe scrolls the list, not the document', async ({ page }) => {
    await loginAsAdmin(page);
    await mockOrdersFeed(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await page.locator('.dash-activity').getByText('Orders', { exact: true }).click();
    await expect(page.locator('.lp-order-scroll')).toBeVisible();

    const { before, after } = await touchSwipeOrderList(page, { yDistance: -150 });
    expect(before.listTop).toBe(0);
    expect(after.listTop, 'order list did not scroll on a real touch swipe').toBeGreaterThan(0);
    expect(after.pageY).toBe(before.pageY);
  });

  test('ActivityLogModal (navbar `h` shortcut): touch swipe scrolls the list, not the document', async ({ page }) => {
    await loginAsAdmin(page);
    await mockOrdersFeed(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await page.locator('body').click();
    await page.keyboard.press('h');
    await expect(page.locator('.canonical-modal-panel.alm-panel')).toBeVisible();
    // `h` opens the modal on the last-used tab (activityStore.activeTab), not
    // necessarily Orders — select the Orders tab explicitly.
    await page.locator('.canonical-modal-panel.alm-panel').getByRole('tab', { name: /^orders$/i }).click();
    await expect(page.locator('.lp-order-scroll')).toBeVisible();

    const { before, after } = await touchSwipeOrderList(page);
    expect(before.listTop).toBe(0);
    expect(after.listTop, 'order list did not scroll on a real touch swipe').toBeGreaterThan(0);
    expect(after.pageY).toBe(before.pageY);
  });
});
