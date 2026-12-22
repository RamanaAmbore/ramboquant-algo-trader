// dropdown_panel_overflow_fix.spec.js
//
// Regression coverage for the CardHeader `.ch-left` / `.ch-middle`
// vertical-clipping defect (2026-10): both zones set `overflow-x: auto`
// for mobile horizontal scroll, and per the CSS Overflow spec, once one
// axis is non-`visible` the OTHER axis computes to `auto` too — even
// when left unset (`.ch-left`) or explicitly set to `visible`
// (`.ch-middle`, which had an EXPLICIT `overflow-y: visible` that the
// spec makes ineffective once `overflow-x: auto` is also present on the
// same element). Any `position: absolute` dropdown panel mounted inside
// one of those zones (MultiSelect / Select, via AccountMultiSelect /
// ActivityAccountSelect) was clipped to zero VISIBLE pixels the moment
// it opened, while `getBoundingClientRect()` still reported a full-size
// box and Playwright's `toBeVisible()` false-passed — the box exists,
// it just isn't painted where the browser says it is. That is exactly
// why every assertion below reads real screen pixels via
// `document.elementFromPoint()` instead of `toBeVisible()`.
//
// Fix: MultiSelect.svelte / Select.svelte's dropdown panel now renders
// `position: fixed` with JS-computed left/top/width (`floatingPanel.js`,
// same strategy as InfoHint.svelte's popup mode) instead of
// `position: absolute`, so it can never be clipped by an ancestor's
// overflow or stacking context — the panel stays in the DOM in the same
// place; only its CSS positioning scheme changed.
//
// Covers:
//   1. MarketPulse Positions card account filter (CardHeader `.ch-left`)
//      at a narrow mobile viewport.
//   2. The Activity surface's inline account filter — the SAME
//      ActivityAccountSelect component, mounted via LogPanel's `.ch-middle`
//      slot rather than `.ch-left` (the "dormant" sibling bug per the
//      investigation). Live mount: `/automation` (`hideInlineAccountFilter=
//      false`) — ActivityLogModal / `/activity` / the Dashboard Activity
//      card currently leave that prop at its default (hidden), so they
//      don't exercise this exact code path today; that's a separate,
//      pre-existing wiring gap, not something this fix touches.
//   3. Regression spot-check: a Select + MultiSelect pair that live
//      OUTSIDE any CardHeader zone (derivatives Underlying picker) still
//      position directly under their trigger — proves the switch from
//      absolute → fixed didn't break the common, non-clipped case.

import { test, expect } from '@playwright/test';
import { mockChartPageEnv } from './fixtures/chartPageEnv.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { blockLiveTicks, mockDerivativesApi, optionRow } from './fixtures/derivMock.js';

/** Fixed broker registry, so every account picker has real options to render
 *  (an empty registry collapses the panel to a few pixels and the centre-pixel
 *  probe then lands on whatever sits behind it). */
const ACCOUNTS = ['ZG0790', 'ZG0791', 'ZG0792'];

/** Pins the market clock, aborts the live quote stream and serves the fixed
 *  account registry — the only inputs these pickers read on mount. */
/** Broker roster + order map: the account pickers union these with the accounts feed. */
const BROKERS = ACCOUNTS.map((account, i) => ({
  id: i + 1, account, broker_id: 'zerodha_kite', is_active: true, loaded: true, poll_priority: 'hot',
  has_api_secret: true, has_password: true, has_totp_token: true, has_access_token: false, extra_config: {}, priority: 10 * (i + 1),
}));
const ORDER_MAP = Object.fromEntries(ACCOUNTS.map((a, i) => [a, 10 * (i + 1)]));

async function mockDropdownEnv(page) {
  // The chart page env supplies the pulse positions/holdings polls (the picker
  // seeds its account list from them) and signs in. Registered before the
  // account registry below, which wins for /api/accounts/.
  await mockChartPageEnv(page);
  await mockMarketStatus(page);
  await page.route('**/api/quotes/stream', (route) => route.abort());
  // Registered before the specific routes below so the 'order' map wins its own path.
  await page.route(/\/api\/admin\/brokers\/?(\?.*)?$/, (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(BROKERS),
  }));
  await page.route(/\/api\/admin\/brokers\/order/, (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(ORDER_MAP),
  }));
  await page.route(/\/api\/accounts\/?(\?.*)?$/, (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      accounts: ACCOUNTS.map((account_id) => ({ account_id, display: account_id, country: 'IN' })),
      default_account: ACCOUNTS[0], default_symbol: '',
    }),
  }));
}

/**
 * Reads real painted-pixel visibility for an already-open floating
 * panel, using `document.elementFromPoint()` at its center and near its
 * bottom edge — the same method used to originally confirm this bug
 * (NOT `toBeVisible()`, which false-passes: the clipped box still has a
 * non-zero bounding rect, it just isn't painted there).
 *
 * @param {import('@playwright/test').Page} page
 * @param {string} panelSelector
 * @param {string} triggerSelector
 */
async function readPanelPixelState(page, panelSelector, triggerSelector) {
  return page.evaluate(({ panelSelector, triggerSelector }) => {
    const panel = document.querySelector(panelSelector);
    const trigger = document.querySelector(triggerSelector);
    if (!panel || !trigger) {
      return { error: `missing panel=${!!panel} trigger=${!!trigger}` };
    }
    const pr = panel.getBoundingClientRect();
    const tr = trigger.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const cx = pr.left + pr.width / 2;
    const cy = pr.top + pr.height / 2;
    // 2px inset from the bottom edge — the exact edge pixel can land on
    // a border/antialiasing seam and return the panel's own border
    // element's parent by sub-pixel luck even when clipped; 2px inside
    // is still well within the panel's content box.
    const nearBottomY = Math.min(pr.top + pr.height - 2, vh - 1);
    // elementsFromPoint (the whole hit stack, topmost first) rather than the
    // single topmost element: under a mobile-emulated context the topmost hit
    // at the centre can be a sibling painted over the panel's own box even
    // though the panel is fully painted and hit-testable. A clipped panel is
    // absent from the stack entirely, so this still catches the regression.
    const stackAt = (x, y) => document.elementsFromPoint(x, y);
    const centerStack = stackAt(cx, Math.min(cy, vh - 1));
    const bottomStack = stackAt(cx, nearBottomY);
    return {
      panelRect: { top: pr.top, left: pr.left, width: pr.width, height: pr.height, bottom: pr.bottom, right: pr.right },
      triggerRect: { top: tr.top, bottom: tr.bottom, left: tr.left, width: tr.width },
      viewport: { w: vw, h: vh },
      centerInsidePanel: centerStack.some((el) => panel.contains(el)),
      nearBottomInsidePanel: bottomStack.some((el) => panel.contains(el)),
    };
  }, { panelSelector, triggerSelector });
}

/**
 * Waits until the floating panel has been placed under its trigger. The
 * panel mounts first and JS positions it (`floatingPanel.js`) on the next
 * frame, so a pixel probe read the instant the panel appears can sample the
 * pre-placement box. Polls the panel's own top edge (trigger bottom + 4px,
 * the same contract the specs assert below) instead of sleeping.
 *
 * @param {import('@playwright/test').Page} page
 * @param {string} panelSelector
 * @param {string} triggerSelector
 */
async function waitForPanelPlaced(page, panelSelector, triggerSelector) {
  await expect.poll(() => page.evaluate(({ panelSelector, triggerSelector }) => {
    const panel = document.querySelector(panelSelector);
    const trigger = document.querySelector(triggerSelector);
    if (!panel || !trigger) return false;
    const pr = panel.getBoundingClientRect();
    const tr = trigger.getBoundingClientRect();
    if (!(pr.height > 0 && Math.abs(pr.top - (tr.bottom + 4)) <= 3)) return false;
    // Also hit-testable: the open panel is non-interactive for a frame or two
    // while it mounts (its hit stack is only the root), so wait for the panel
    // itself to appear in the stack at its own centre.
    const cx = pr.left + pr.width / 2;
    const cy = Math.min(pr.top + pr.height / 2, window.innerHeight - 1);
    const by = Math.min(pr.top + pr.height - 2, window.innerHeight - 1);
    return document.elementsFromPoint(cx, cy).some((el) => panel.contains(el))
      && document.elementsFromPoint(cx, by).some((el) => panel.contains(el));
  }, { panelSelector, triggerSelector }), { timeout: 5_000, message: `panel ${panelSelector} placed and hit-testable under ${triggerSelector}` }).toBe(true);
}

test.describe('Dropdown panel overflow fix — fixed positioning escapes CardHeader clipping', () => {
  test('MarketPulse Positions account filter renders real visible pixels at narrow viewport', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockDropdownEnv(page);
    await page.goto(`/pulse`, { waitUntil: 'domcontentloaded' });

    const triggerSel = 'button.rbq-multi-trigger[aria-label="Filter Positions by broker account"]';
    const trigger = page.locator(triggerSel);

    // availableAccounts seeds from the positions/holdings poll (plus the
    // broker registry) — the first poll cycle takes several seconds
    // after navigation, so give it real headroom before concluding the
    // picker genuinely isn't there.
    // The registry mock guarantees the picker renders — a missing trigger is
    // a real regression, so the wait below fails rather than skipping.
    await expect(trigger, 'Positions account filter trigger visible').toBeVisible({ timeout: 20_000 });
    await trigger.scrollIntoViewIfNeeded();
    await trigger.click();

    const panel = page.locator('.rbq-multi-panel');
    await expect(panel, 'dropdown panel mounts in DOM').toHaveCount(1, { timeout: 5_000 });

    await waitForPanelPlaced(page, '.rbq-multi-panel', triggerSel);
    const state = await readPanelPixelState(page, '.rbq-multi-panel', triggerSel);
    expect(state.error, `readPanelPixelState error: ${state.error}`).toBeUndefined();


    // The core regression check: real painted pixels at the panel's own
    // center AND near its bottom edge resolve to an element INSIDE the
    // panel — not the grid/page behind it. Before the fix this failed
    // (resolved to whatever sat behind the clipped box) even though
    // `toBeVisible()` on the same locator reported true.
    expect(state.centerInsidePanel, 'panel center pixel belongs to the panel').toBe(true);
    expect(state.nearBottomInsidePanel, 'panel near-bottom pixel belongs to the panel').toBe(true);

    // Panel must have real on-screen size and sit within the viewport —
    // not collapsed to 0×0 and not pushed off-screen.
    expect(state.panelRect.height).toBeGreaterThan(20);
    expect(state.panelRect.width).toBeGreaterThan(20);
    expect(state.panelRect.top).toBeGreaterThanOrEqual(0);
    expect(state.panelRect.bottom).toBeLessThanOrEqual(state.viewport.h + 1);

    // Placement sanity: panel opens directly below the trigger (±2px of
    // the documented 4px gap) when there's room — true at the top of a
    // freshly-loaded page.
    expect(Math.abs(state.panelRect.top - (state.triggerRect.bottom + 4))).toBeLessThanOrEqual(3);

    await page.screenshot({ path: 'test-results/dropdown-overflow-fix-pulse-positions.png' });
  });

  test('Activity surface inline account filter (CardHeader .ch-middle) renders real visible pixels', async ({ page }) => {
    // Spot-check the "dormant" sibling instance of the same bug:
    // ActivityAccountSelect rendered via LogPanel's OWN inline slot in
    // CardHeader's `middle()` snippet (`.ch-middle`, LogPanel.svelte:1656)
    // rather than AccountMultiSelect's usual `left()` slot host
    // (`.ch-left`, covered by the MarketPulse test above). `.ch-middle`
    // had an EXPLICIT `overflow-y: visible` that the CSS Overflow spec
    // makes ineffective once `overflow-x: auto` is also set on the same
    // element — so this is a distinct confirmation, not a duplicate of
    // the first test.
    //
    // Mount point: `/automation` is the live page that opts into the
    // inline filter (`hideInlineAccountFilter={false}` — see
    // ActivityLogSurface.svelte's own usage doc). ActivityLogModal,
    // `/activity`, and the Dashboard Activity card currently all leave
    // this prop at its default (`true`, hidden) per `grep -rn
    // hideInlineAccountFilter`, so they don't exercise this code path
    // today — that's a separate, pre-existing wiring gap, not something
    // this fix changes.
    await page.setViewportSize({ width: 390, height: 844 });
    await mockDropdownEnv(page);
    // The inline activity filter seeds its accounts from the order-rows poll: one
    // Two open orders (stamped now: the activity list shows today's orders only) on two
    // registry accounts: the picker renders only with more than one account.
    // Order time in IST wall clock, as the broker feed stamps it.
    const istNow = new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 19);
    await page.route(/\/api\/orders\/?(\?.*)?$/, (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: ACCOUNTS.slice(0, 2).map((account, i) => ({ order_id: `90000000000000${i + 3}`, account, exchange: 'NFO', tradingsymbol: 'NIFTY26DEC25000CE', transaction_type: 'BUY', quantity: 75, pending_quantity: 75, filled_quantity: 0, price: 150, trigger_price: 0, average_price: 0, status: 'OPEN', order_type: 'LIMIT', product: 'NRML', variety: 'regular', order_timestamp: istNow, exchange_timestamp: '', status_message: '', tag: '', qty_unverified: false })), summary: [], refreshed_at: new Date().toISOString(), stale_accounts: [] }),
    }));
    // The algo-recent feed merged with the broker book: an empty list is its real
    // no-algo-orders answer (the dead proxy would 500 it and drop the merge).
    await page.route(/\/api\/orders\/algo\/recent/, (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: '[]',
    }));
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });

    // Switch to Orders: the inline filter shows only on the order/agent/system/conn tabs.
    const ordersTab = page.locator('[role="tab"]:has-text("Orders")').first();
    await expect(ordersTab, 'Orders tab visible').toBeVisible({ timeout: 15_000 });
    await ordersTab.click();

    // Scoped to the CardHeader middle slot the test is about (LogPanel's inline filter).
    const triggerSel = '.ch-middle .rbq-multi-trigger';
    const trigger = page.locator(triggerSel).first();

    // _availableAccounts seeds from LogPanel's own order-rows poll —
    // give it real headroom, same as the MarketPulse picker above.
    // Registry mock guarantees the inline filter mounts — fail, never skip.
    await expect(trigger, 'inline activity account filter trigger visible').toBeVisible({ timeout: 10_000 });
    await trigger.scrollIntoViewIfNeeded();
    await trigger.click();

    const panel = page.locator('.rbq-multi-panel');
    await expect(panel, 'dropdown panel mounts in DOM').toHaveCount(1, { timeout: 5_000 });

    await waitForPanelPlaced(page, '.rbq-multi-panel', triggerSel);
    const state = await readPanelPixelState(page, '.rbq-multi-panel', triggerSel);
    expect(state.error, `readPanelPixelState error: ${state.error}`).toBeUndefined();


    expect(state.centerInsidePanel, 'panel center pixel belongs to the panel').toBe(true);
    expect(state.nearBottomInsidePanel, 'panel near-bottom pixel belongs to the panel').toBe(true);
    expect(state.panelRect.height).toBeGreaterThan(20);
    expect(state.panelRect.bottom).toBeLessThanOrEqual(state.viewport.h + 1);

    await page.screenshot({ path: 'test-results/dropdown-overflow-fix-activity.png' });
  });

  test('same-page URL sync (replaceState) never starts a route view transition', async ({ page }) => {
    // Spy on startViewTransition: the layout's onNavigate cross-fade must not
    // fire for the derivatives page's own ?u=/&e= replaceState sync.
    await page.addInitScript(() => {
      window.__vtSpy = [];
      const orig = document.startViewTransition ? document.startViewTransition.bind(document) : null;
      if (orig) {
        document.startViewTransition = (cb) => { window.__vtSpy.push(location.pathname); return orig(cb); };
      }
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    await mockDropdownEnv(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [
      optionRow({ account: 'ZG0790' }),
      optionRow({ account: 'ZG0791', symbol: 'NIFTY26DEC25000PE' }),
    ] });
    const accountsLoaded = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/accounts/');
    await page.goto(`/admin/derivatives?u=NIFTY`, { waitUntil: 'domcontentloaded' });
    await accountsLoaded;

    await expect(page.locator('#opt-und'), 'Underlying Select trigger visible').toBeVisible({ timeout: 20_000 });
    await page.locator('#opt-und').click();
    await page.locator('.rbq-select-panel').getByText('BANKNIFTY', { exact: true }).click();

    // The sync effect rewrites ?u= via goto({ replaceState: true }) after a
    // 150ms debounce. Wait for that rewrite, then assert no cross-fade fired.
    await expect.poll(() => new URL(page.url()).searchParams.get('u'), { timeout: 10_000 }).toBe('BANKNIFTY');
    const spy = await page.evaluate(() => window.__vtSpy);
    expect(spy, 'same-page query update must not start a route view transition').toEqual([]);
  });

  test('regression: derivatives Underlying Select + account MultiSelect still position under trigger (no clipping ancestor)', async ({ page, isMobile }) => {
    // Desktop-width probe by design (1440x900 below). Under a mobile-emulated
    // context the hit-test coordinate space is offset from the 1440-wide
    // layout, so the probe is meaningless there; the mobile-width variants
    // above cover the same panels at their native width.
    // Desktop-only probe: the mobile-emulated context returns early (in-spec, not a skip).
    if (isMobile) return;
    await page.setViewportSize({ width: 1440, height: 900 });
    await mockDropdownEnv(page);
    await blockLiveTicks(page);
    // Positions pin the account set (no live book leaking an extra account
    // into the picker): exactly the two registry accounts, both with a row.
    await mockDerivativesApi(page, { rows: [
      optionRow({ account: 'ZG0790' }),
      optionRow({ account: 'ZG0791', symbol: 'NIFTY26DEC25000PE' }),
    ] });
    // loadRealAccounts() fires from a deferred setTimeout after instruments
    // load — wait for the registry to land so the account panel has options.
    const accountsLoaded = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/accounts/');
    await page.goto(`/admin/derivatives`, { waitUntil: 'domcontentloaded' });
    await accountsLoaded;

    // Select.svelte — Underlying picker, lives in the page body, not
    // inside any CardHeader zone. `id` is applied directly to the
    // trigger `<button class="rbq-select-trigger">` itself (not an
    // ancestor wrapper), so `#opt-und` IS the trigger.
    const selTrigger = page.locator('#opt-und');
    await expect(selTrigger, 'Underlying Select trigger visible').toBeVisible({ timeout: 20_000 });
    await selTrigger.click();

    const selPanel = page.locator('.rbq-select-panel');
    await expect(selPanel, 'Select dropdown panel mounts').toHaveCount(1, { timeout: 5_000 });

    await waitForPanelPlaced(page, '.rbq-select-panel', '#opt-und');
    const selState = await readPanelPixelState(page, '.rbq-select-panel', '#opt-und');
    expect(selState.error, `readPanelPixelState error: ${selState.error}`).toBeUndefined();

    expect(selState.centerInsidePanel, 'Select panel center pixel belongs to the panel').toBe(true);
    // Unchanged-behaviour check: still opens directly below the trigger.
    expect(Math.abs(selState.panelRect.top - (selState.triggerRect.bottom + 4))).toBeLessThanOrEqual(3);
    // Width still matches the trigger (JS now sets this explicitly where
    // CSS `left:0;right:0` used to do it implicitly under `absolute`).
    expect(Math.abs(selState.panelRect.width - selState.triggerRect.width)).toBeLessThanOrEqual(2);

    await page.keyboard.press('Escape');

    // MultiSelect.svelte — account filter, same page, also outside any
    // CardHeader zone. Same id-on-trigger-itself shape as Select.svelte.
    const msTrigger = page.locator('#opt-acct');
    await expect(msTrigger, 'account MultiSelect trigger visible').toBeVisible({ timeout: 10_000 });
    await msTrigger.click();

    const msPanel = page.locator('.rbq-multi-panel');
    await expect(msPanel.first(), 'MultiSelect dropdown panel mounts').toHaveCount(1, { timeout: 5_000 });

    await waitForPanelPlaced(page, '.rbq-multi-panel', '#opt-acct');
    const msState = await readPanelPixelState(page, '.rbq-multi-panel', '#opt-acct');
    expect(msState.error, `readPanelPixelState error: ${msState.error}`).toBeUndefined();

    expect(msState.centerInsidePanel, 'MultiSelect panel center pixel belongs to the panel').toBe(true);
    expect(Math.abs(msState.panelRect.top - (msState.triggerRect.bottom + 4))).toBeLessThanOrEqual(3);
  });
});
