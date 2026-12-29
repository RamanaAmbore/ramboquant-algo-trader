/**
 * Regression guard: main-thread responsiveness during RefreshButton clicks.
 *
 * Root cause fixed (2026-06-28): `liveSpot` and `_legsExpPnlTotal` read
 * `_underlyingQuotes[selectedUnderlying]?.ltp` as a tracked reactive dep.
 * `_underlyingQuotes` is replaced wholesale every 30 s, triggering a
 * synchronous cascade through 6+ $derived computations and a full
 * OptionsPayoff SVG re-render — starving the main thread of click events.
 *
 * Root causes fixed (2026-06-30) for remaining pages:
 *
 *   /pulse — MarketPulse.svelte:
 *     `positions = $derived(positionsStore.value)` → `unifiedRows = $derived.by`
 *     → `buildUnified()` (large computation) ran synchronously when
 *     `positionsStore.set()` was called from `loadPulse()`. Fix: bridge via
 *     `$effect → $state` so the downstream derived chain is scheduled, not
 *     inline with the store write.
 *
 *   /dashboard:
 *     `_positionsRaw = $derived(positionsStore.value)` → `_positions` →
 *     `_positionsSummary` → `_positionsTotal` → `$effect grid.setGridOption`
 *     ran as a synchronous long task. Fix: same `$effect → $state` bridge.
 *
 * Determinism (Dec 2026 campaign): every test pins the market to OPEN, aborts
 * the live quote stream and websockets, and serves the book / holdings /
 * settings / watchlist APIs from fixtures, so no assertion depends on the
 * wall clock, the live book, or dev-server load. Timing windows that measure
 * a rate or heap growth are deliberate observation windows (in-page timers),
 * not arbitrary sleeps; every other wait is an explicit element, request or
 * in-page condition.
 *
 * This spec asserts per page:
 *   1. No long tasks (>100 ms) during a button-click interaction.
 *   2. Button click-to-visible-feedback latency <350 ms.
 *   3. JS heap growth during an observation window <5 MB/min (leak guard).
 *   4. Relevant API request rate is sane.
 *
 * Runs against the configured baseURL (the dev server) with the API mocked where the
 * page feeds are read; see the mock helpers above.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockDerivativesApi, blockLiveTicks } from './fixtures/derivMock.js';


// ── Shared helpers ──────────────────────────────────────────────────────────

/** Inject long-task PerformanceObserver before page navigation. */
async function instrumentLongTasks(page) {
  await page.addInitScript(() => {
    window.__longTasks = [];
    try {
      const obs = new PerformanceObserver(list => {
        for (const e of list.getEntries()) {
          window.__longTasks.push({ duration: e.duration, startTime: e.startTime });
        }
      });
      obs.observe({ type: 'longtask', buffered: true });
    } catch (_) {
      // longtask not supported in this browser build — the assertions below
      // then read an empty list, which is the documented behaviour.
    }
  });
}

/** Measure JS heap in MB. */
async function heapMB(page) {
  return page.evaluate(() =>
    (window.performance?.memory?.usedJSHeapSize ?? 0) / (1024 * 1024)
  );
}

/**
 * Deliberate observation window, measured on the page clock. Used only where
 * the assertion is a RATE or a GROWTH over time (heap, request rate) and no
 * DOM/request condition can stand in for it.
 */
function observationWindow(page, ms) {
  return page.evaluate((d) => new Promise((r) => setTimeout(r, d)), ms);
}

/** Resolve once the page's RefreshButton is present and idle. */
async function waitForRefreshIdle(page) {
  const btn = page.locator('.page-header .rf-btn').first();
  await expect(btn).toBeVisible({ timeout: 30_000 });
  await expect(btn).not.toHaveClass(/rf-spinning/, { timeout: 15_000 });
  return btn;
}

/**
 * Click the page-header RefreshButton and measure click-to-feedback latency
 * and the long tasks the click produced.
 */
async function clickRefreshAndMeasure(page) {
  // Window start: the observer's buffered entries (page-load tasks) can be
  // delivered after this clear, so only tasks that begin at/after the click
  // count toward this click's budget.
  const tWindow = await page.evaluate(() => { window.__longTasks = []; return performance.now(); });
  const refreshBtn = page.locator('.page-header .rf-btn').first();
  await expect(refreshBtn).toBeVisible({ timeout: 10_000 });

  // Latency is measured IN-PAGE, from the input event's own timestamp to the
  // first feedback the page produces for it. Timing it from the Playwright side
  // was wrong twice over: listeners attached after click() returns (dispatch
  // takes ~70 ms) missed a fast fixture-backed refresh and sat out their full
  // 350 ms timeout, and a race against ANY /api request let an unrelated
  // background poll satisfy it. "feedback" = the button enters loading (spinner
  // class) OR an /api request that starts at/after the press completes. A
  // blocked main thread delays the observer callbacks, so it still measures
  // long and fails the 350 ms budget below.
  await page.evaluate(() => {
    const fb = { t0: null, tf: null };
    window.__fb = fb;
    const note = () => { if (fb.t0 != null && fb.tf == null) fb.tf = performance.now(); };
    document.addEventListener('pointerdown', (e) => { fb.t0 = e.timeStamp; }, { capture: true, once: true });
    new MutationObserver(() => {
      if (document.querySelector('.rf-btn.rf-spinning')) note();
    }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ['class'], childList: true });
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) {
        if (fb.t0 != null && e.startTime >= fb.t0 && /\/api\//.test(e.name)) note();
      }
    }).observe({ type: 'resource' });
  });
  await refreshBtn.click();
  await page.waitForFunction(() => window.__fb?.tf != null, null, { timeout: 1000 }).catch(() => null);
  const clickToFeedbackMs = await page.evaluate(() => {
    const fb = window.__fb;
    return fb && fb.t0 != null && fb.tf != null ? Math.round(fb.tf - fb.t0) : 1000;
  });
  console.log(`[click] refresh → feedback: ${clickToFeedbackMs} ms`);

  // Drain: wait for the refresh to finish, then one full frame + macrotask so
  // any task the click queued has run and been reported to the observer.
  await expect(refreshBtn).not.toHaveClass(/rf-spinning/, { timeout: 15_000 });
  await page.evaluate(() => new Promise((r) =>
    requestAnimationFrame(() => setTimeout(r, 0))));

  const longTasks = await page.evaluate((t0) => (window.__longTasks ?? []).filter((t) => t.startTime >= t0), tWindow);
  const maxLongTask = longTasks.length > 0
    ? Math.max(...longTasks.map(t => t.duration))
    : 0;
  console.log(`[long-tasks] count: ${longTasks.length}, max: ${maxLongTask.toFixed(1)} ms`);
  return { clickToFeedbackMs, longTasks, maxLongTask };
}

/**
 * Assert the common perf dimensions after a click:
 *   1. Max long task < 100 ms (RAIL interaction budget).
 *   2. Click-to-feedback < 350 ms.
 *   3. JS heap growth during the observation window < 5 MB/min.
 */
function assertPerfDimensions({ maxLongTask, clickToFeedbackMs, heapGrowthPerMin }) {
  expect(maxLongTask,
    `Max long-task was ${maxLongTask.toFixed(1)} ms — main-thread blocked`
  ).toBeLessThan(100);
  expect(clickToFeedbackMs,
    `Click-to-feedback took ${clickToFeedbackMs} ms — main thread was blocked`
  ).toBeLessThan(350);
  expect(heapGrowthPerMin,
    `JS heap growing at ${heapGrowthPerMin.toFixed(2)} MB/min — possible memory leak`
  ).toBeLessThan(5);
}

/** Heap growth over a fixed observation window. */
async function settleAndMeasureHeap(page, settleSecs = 20) {
  const before = await heapMB(page);
  await observationWindow(page, settleSecs * 1000);
  const after = await heapMB(page);
  const growthPerMin = (after - before) / (settleSecs / 60);
  console.log(`[heap] before: ${before.toFixed(1)} MB, after ${settleSecs}s: ${after.toFixed(1)} MB, growth: ${growthPerMin.toFixed(2)} MB/min`);
  return { heapGrowthPerMin: growthPerMin };
}

/**
 * Seed sessionStorage + the auth header with a pre-captured JWT so the page
 * boots as an authenticated operator. Call BEFORE page.goto().
 *
 * @param {import('@playwright/test').Page} page
 * @param {string} jwt
 */
async function seedAuth(page, jwt) {
  await page.addInitScript((token) => {
    sessionStorage.setItem('ramboq_token', token);
    const parts = token.split('.');
    if (parts.length === 3) {
      try {
        const payload = JSON.parse(atob(parts[1].replace(/-/g, '+').replace(/_/g, '/')));
        sessionStorage.setItem('ramboq_user', JSON.stringify({
          username: payload.sub,
          role: payload.role,
          display_name: payload.display_name,
        }));
      } catch (_) { /* malformed payload: the auth store falls back to whoami */ }
    }
  }, jwt);
}

/**
 * Pin the environment shared by every test: market open, live ticks blocked,
 * whoami granting manage_settings (for the settings-list ordering case).
 * @param {import('@playwright/test').Page} page
 */
async function pinEnvironment(page) {
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await blockLiveTicks(page);
  // The layout fetches /api/settings/polling after load and applies
  // polling.idle_timeout_min to the hibernation threshold. An unmocked live
  // response landing after a test sets its own threshold would overwrite it
  // (back to the 5-min default), so the settings feed is pinned to the
  // in-code defaults (an empty list is the documented fallback).
  await page.route(/\/api\/(admin\/settings|settings\/polling)/, (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify([]),
  }));
  await page.route('**/api/auth/whoami', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      username: 'rambo', role: 'admin', display_name: 'Test Operator',
      caps: ['manage_settings'],
    }),
  }));
}

/** Book-backed pages (/pulse, /dashboard): fixture book + pinned environment. */
async function mockBookPage(page) {
  await pinEnvironment(page);
  await mockPulseEnv(page);
  await page.route('**/api/charts/intraday-equity**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ points: [] }),
  }));
  await page.route('**/api/nav/latest**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({}),
  }));
}

/** /admin/derivatives: derivatives fixture + pinned environment. */
async function mockDerivativesPage(page) {
  await pinEnvironment(page);
  await mockDerivativesApi(page);
  await page.route('**/api/admin/hedge-proxies**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify({ proxies: [] }),
  }));
}

/**
 * Record every class transition of the page-header RefreshButton in-page,
 * with a timestamp and the spinner SVG colour at that moment. The log is
 * analysed by the test, so transient states (a spinner lasting a few ms
 * against a fast fixture) are observed rather than sampled.
 */
async function recordRefreshButton(page) {
  await page.evaluate(() => {
    window.__rfLog = [];
    let last = null;
    const sample = () => {
      const b = document.querySelector('.page-header .rf-btn');
      if (!b) return;
      const cls = b.className;
      if (cls === last) return;
      last = cls;
      const svg = b.querySelector('svg');
      const icon = b.querySelector('svg');
      window.__rfLog.push({
        t: performance.now(),
        cls,
        color: svg ? getComputedStyle(svg).color : '',
        anim: icon ? getComputedStyle(icon).animationName : '',
      });
    };
    new MutationObserver(sample).observe(document.body, {
      subtree: true, attributes: true, attributeFilter: ['class'], childList: true,
    });
    sample();
  });
}

/** Resolve with the first log entry matching `pred`, polling in-page. */
function waitForRfEntry(page, predSource) {
  return page.waitForFunction((src) => {
    const pred = new Function('e', `return (${src})(e);`);
    return (window.__rfLog || []).some(pred);
  }, predSource.toString(), { timeout: 20_000 });
}

// ── Single-login helper ─────────────────────────────────────────────────────

/** @type {string} */
let _sharedJwt = '';

/**
 * Login once, capture JWT. Call from beforeAll.
 * @param {import('@playwright/test').Browser} browser
 */
async function ensureJwtWithBrowser(browser) {
  if (_sharedJwt) return;
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  try {
    const { token } = await loginAsAdmin(page);
    if (!token) throw new Error('Login succeeded but no token found in sessionStorage');
    _sharedJwt = token;
    console.log('[auth] JWT captured for shared use');
  } finally {
    await page.close();
    await ctx.close();
  }
}

// ── /admin/derivatives perf ──────────────────────────────────────────────────

test.describe('/admin/derivatives — RefreshButton click: no main-thread block', () => {
  test.setTimeout(120_000);

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(60_000);
    await ensureJwtWithBrowser(browser);
  });

  test('chromium-desktop: max long task < 100 ms, click-to-feedback < 350 ms', async ({ page }, testInfo) => {
    // Desktop-named measurement: the mobile-portrait project runs the 390px contract below instead.
    if (testInfo.project.name !== 'chromium-desktop') return;
    await instrumentLongTasks(page);
    await seedAuth(page, _sharedJwt);
    await mockDerivativesPage(page);
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-root-wrapper, .card, main').first()
      .waitFor({ state: 'visible', timeout: 30_000 });
    await waitForRefreshIdle(page);
    const { heapGrowthPerMin } = await settleAndMeasureHeap(page, 20);
    const perf = await clickRefreshAndMeasure(page);
    assertPerfDimensions({ ...perf, heapGrowthPerMin });
  });

  test('chromium-mobile: 390×844 — same perf contract', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await instrumentLongTasks(page);
    await seedAuth(page, _sharedJwt);
    await mockDerivativesPage(page);
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-root-wrapper, .card, main').first()
      .waitFor({ state: 'visible', timeout: 30_000 });
    await waitForRefreshIdle(page);
    const { heapGrowthPerMin } = await settleAndMeasureHeap(page, 20);
    const perf = await clickRefreshAndMeasure(page);
    assertPerfDimensions({ ...perf, heapGrowthPerMin });
  });
});

// ── /pulse perf ─────────────────────────────────────────────────────────────

test.describe('/pulse — RefreshButton click: no main-thread block', () => {
  test.setTimeout(120_000);

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(60_000);
    await ensureJwtWithBrowser(browser);
  });

  test('chromium-desktop: max long task < 100 ms, click-to-feedback < 350 ms', async ({ page }, testInfo) => {
    // Desktop-named measurement: the mobile-portrait project runs the 390px contract below instead.
    if (testInfo.project.name !== 'chromium-desktop') return;
    await instrumentLongTasks(page);
    await seedAuth(page, _sharedJwt);
    await mockBookPage(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-row').first().waitFor({ state: 'visible', timeout: 30_000 });
    await waitForRefreshIdle(page);
    const { heapGrowthPerMin } = await settleAndMeasureHeap(page, 20);
    const perf = await clickRefreshAndMeasure(page);
    assertPerfDimensions({ ...perf, heapGrowthPerMin });
  });

  test('chromium-mobile: 390×844 — same perf contract', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await instrumentLongTasks(page);
    await seedAuth(page, _sharedJwt);
    await mockBookPage(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-row').first().waitFor({ state: 'visible', timeout: 30_000 });
    await waitForRefreshIdle(page);
    const { heapGrowthPerMin } = await settleAndMeasureHeap(page, 20);
    const perf = await clickRefreshAndMeasure(page);
    assertPerfDimensions({ ...perf, heapGrowthPerMin });
  });
});

// ── /pulse — loadPulse store migration: request-rate guard ─────────────────
//
// Expected rate (post-migration, ~24 req/min) — layout book poller 5 s cadence
// for positions + holdings. Before migration ~36/min. This guards against a
// regression to direct fetchPositions() calls.

test.describe('loadPulse store migration — request-rate guard', () => {
  test.setTimeout(120_000);

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(60_000);
    await ensureJwtWithBrowser(browser);
  });

  test('chromium-desktop: /positions request rate < 30/min over 30 s', async ({ page }, testInfo) => {
    // Desktop-named measurement: the mobile-portrait project runs the 390px contract below instead.
    if (testInfo.project.name !== 'chromium-desktop') return;
    const posReqs = [];
    page.on('request', (req) => {
      if (req.url().includes('/api/positions')) posReqs.push(Date.now());
    });
    await seedAuth(page, _sharedJwt);
    await mockBookPage(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-row').first().waitFor({ state: 'visible', timeout: 30_000 });

    const t0 = Date.now();
    await observationWindow(page, 30_000);
    const elapsed = (Date.now() - t0) / 60_000;
    const rate = posReqs.length / elapsed;
    console.log(`[rate] /positions: ${posReqs.length} reqs in 30 s → ${rate.toFixed(1)}/min`);

    expect(rate,
      `positions rate ${rate.toFixed(1)}/min exceeds 30/min — likely regression to direct fetchPositions() calls`
    ).toBeLessThan(30);
  });

  test('chromium-desktop: single Refresh fires at most 3 /positions calls', async ({ page }, testInfo) => {
    // Desktop-named measurement: the mobile-portrait project runs the 390px contract below instead.
    if (testInfo.project.name !== 'chromium-desktop') return;
    await seedAuth(page, _sharedJwt);
    await mockBookPage(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-row').first().waitFor({ state: 'visible', timeout: 30_000 });
    const btn = await waitForRefreshIdle(page);
    await recordRefreshButton(page);

    // Count only the requests issued by the click: start counting at the click.
    const posAfterReqs = [];
    page.on('request', (req) => {
      if (req.url().includes('/api/positions')) posAfterReqs.push(Date.now());
    });
    await btn.click();
    await waitForRfEntry(page, (e) => /rf-spinning/.test(e.cls));
    await expect(btn).not.toHaveClass(/rf-spinning/, { timeout: 15_000 });

    console.log(`[rate] single Refresh → ${posAfterReqs.length} /positions calls`);
    expect(posAfterReqs.length,
      `Single Refresh fired ${posAfterReqs.length} /positions calls — expected ≤3`
    ).toBeLessThanOrEqual(3);
  });

  test('chromium-mobile: /positions request rate < 30/min over 30 s', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const posReqs = [];
    page.on('request', (req) => {
      if (req.url().includes('/api/positions')) posReqs.push(Date.now());
    });
    await seedAuth(page, _sharedJwt);
    await mockBookPage(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-row').first().waitFor({ state: 'visible', timeout: 30_000 });

    const t0 = Date.now();
    await observationWindow(page, 30_000);
    const rate = posReqs.length / ((Date.now() - t0) / 60_000);
    console.log(`[rate] mobile /positions: ${posReqs.length} reqs in 30 s → ${rate.toFixed(1)}/min`);
    expect(rate).toBeLessThan(30);
  });
});

// ── RefreshButton spin — visibility-return after hibernation ──────────────────
//
// When the tab returns from hibernation, `postHibernationRefiring` flips true →
// every RefreshButton gains `rf-spinning` + `rf-refiring` and stops within 3 s.
// A brief tab switch (< threshold) must NOT spin the button.

test.describe('RefreshButton spin — visibility-return after hibernation', () => {
  test.setTimeout(120_000);

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(60_000);
    await ensureJwtWithBrowser(browser);
  });

  /** @param {import('@playwright/test').Page} page */
  async function setVisibility(page, state) {
    await page.evaluate(async (s) => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => s });
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => s === 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
      // The app arms its hibernation timer inside the hidden listener and
      // cancels it on return-to-visible. Yield one macrotask after a hide so
      // that timer has fired first; otherwise a fast return cancels the
      // hibernation and the spin never starts (a race, not a product defect).
      if (s === 'hidden') await new Promise((r) => setTimeout(r, 10));
    }, state);
  }

  /** @param {import('@playwright/test').Page} page */
  async function runReconnectTest(page) {
    await seedAuth(page, _sharedJwt);
    await mockBookPage(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-row').first().waitFor({ state: 'visible', timeout: 30_000 });
    const refreshBtn = await waitForRefreshIdle(page);
    await recordRefreshButton(page);

    // Threshold 0 minutes → the hidden transition arms an immediate hibernation.
    await page.evaluate(() => { window.__rbq_setHibMs(0); });
    await setVisibility(page, 'hidden');
    // Return to visible: _exitHibernation() sets postHibernationRefiring.
    await setVisibility(page, 'visible');

    // The log captures the transient spinning + refiring states.
    await waitForRfEntry(page, (e) => /rf-spinning/.test(e.cls) && /rf-refiring/.test(e.cls));
    const refireColor = await page.evaluate(() =>
      (window.__rfLog.find((e) => /rf-refiring/.test(e.cls)) || {}).color);
    console.log(`[reconnect] spinner SVG color during refire: "${refireColor}"`);
    expect(refireColor,
      `Spinner SVG color during refire should be violet-500 rgb(139, 92, 246), got "${refireColor}"`
    ).toBe('rgb(139, 92, 246)');

    // Stops spinning within the 3 s max-wait (5 s assertion budget).
    await expect(refreshBtn).not.toHaveClass(/rf-spinning/, { timeout: 5_000 });
    await expect(refreshBtn).not.toHaveClass(/rf-refiring/, { timeout: 500 });
    console.log('[reconnect] RefreshButton stopped spinning and rf-refiring cleared');
  }

  test('chromium-desktop: RefreshButton spins after hibernation, stops within 3 s', async ({ page }, testInfo) => {
    // Desktop-named measurement: the mobile-portrait project runs the 390px contract below instead.
    if (testInfo.project.name !== 'chromium-desktop') return;
    await runReconnectTest(page);
  });

  test('chromium-mobile: same RefreshButton spin contract on 390×844 viewport', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await runReconnectTest(page);
  });

  // Guard: brief tab switch (< threshold) must NOT spin the RefreshButton.
  test('brief tab-switch (under threshold) — RefreshButton does NOT spin', async ({ page }) => {
    await seedAuth(page, _sharedJwt);
    await mockBookPage(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-row').first().waitFor({ state: 'visible', timeout: 30_000 });
    const refreshBtn = await waitForRefreshIdle(page);
    await recordRefreshButton(page);

    // Default threshold (5 min) is untouched: a 2 s hide must not hibernate.
    await setVisibility(page, 'hidden');
    await observationWindow(page, 2_000);
    await setVisibility(page, 'visible');

    // Observation window after the return, then the log must hold no spin.
    await observationWindow(page, 300);
    const spun = await page.evaluate(() => window.__rfLog.some((e) => /rf-spinning/.test(e.cls)));
    expect(spun, 'brief tab-switch must not spin the RefreshButton').toBe(false);
    await expect(refreshBtn).not.toHaveClass(/rf-spinning/);
    console.log('[reconnect] confirmed: no rf-spinning on brief tab-switch (under 5-min threshold)');
  });
});

// ── RefreshButton color distinction — violet refire vs cyan manual ────────────

test.describe('RefreshButton color — manual click is cyan, not amber', () => {
  test.setTimeout(60_000);

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(30_000);
    await ensureJwtWithBrowser(browser);
  });

  /** @param {import('@playwright/test').Page} page */
  async function runManualColorTest(page) {
    await seedAuth(page, _sharedJwt);
    await mockBookPage(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-row').first().waitFor({ state: 'visible', timeout: 30_000 });
    const refreshBtn = await waitForRefreshIdle(page);
    await recordRefreshButton(page);

    await refreshBtn.click();
    await waitForRfEntry(page, (e) => /rf-spinning/.test(e.cls));
    await expect(refreshBtn).not.toHaveClass(/rf-spinning/, { timeout: 15_000 });

    const manual = await page.evaluate(() =>
      window.__rfLog.filter((e) => /rf-spinning/.test(e.cls) && !/rf-refiring/.test(e.cls)));
    expect(manual.length, 'manual Refresh must enter the spinning state').toBeGreaterThan(0);
    // rf-refiring must NOT be present for a manual click.
    expect(manual.every((e) => !/rf-refiring/.test(e.cls)),
      'Manual Refresh click should NOT set rf-refiring class on the button').toBe(true);
    // SVG colour cyan-400 — NOT amber.
    expect(manual[0].color,
      `Manual Refresh spinner should be cyan-400 rgb(34, 211, 238), got "${manual[0].color}"`
    ).toBe('rgb(34, 211, 238)');
  }

  test('chromium-desktop: manual Refresh has no rf-refiring, SVG is cyan-400', async ({ page }, testInfo) => {
    // Desktop-named measurement: the mobile-portrait project runs the 390px contract below instead.
    if (testInfo.project.name !== 'chromium-desktop') return;
    await runManualColorTest(page);
  });

  test('chromium-mobile: 390×844 — same color contract for manual Refresh', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await runManualColorTest(page);
  });
});

// ── RefreshButton spinner — animation contract ─────────────────────────────
//
// Fix (Jun 2026): the spin glyph is a separate element (`rf-spin-icon`) so the
// spinner always starts from 0. The contract checked here: a click puts the
// button into the spinning state and the glyph element carries the spin class.

test.describe('RefreshButton spinner — animation contract', () => {
  test.setTimeout(60_000);

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(30_000);
    await ensureJwtWithBrowser(browser);
  });

  test('chromium-desktop: spinner class present during loading state on /pulse', async ({ page }, testInfo) => {
    // Desktop-named measurement: the mobile-portrait project runs the 390px contract below instead.
    if (testInfo.project.name !== 'chromium-desktop') return;
    await seedAuth(page, _sharedJwt);
    await mockBookPage(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-row').first().waitFor({ state: 'visible', timeout: 30_000 });
    const refreshBtn = await waitForRefreshIdle(page);
    await recordRefreshButton(page);

    await refreshBtn.click();
    await waitForRfEntry(page, (e) => /rf-spinning/.test(e.cls));
    await expect(refreshBtn).not.toHaveClass(/rf-spinning/, { timeout: 15_000 });
    const spinAnims = await page.evaluate(() =>
      window.__rfLog.filter((e) => /rf-spinning/.test(e.cls)).map((e) => e.anim));
    console.log(`[spinner] rf-spin-icon animation-name while spinning: ${JSON.stringify(spinAnims)}`);
    expect(spinAnims.length).toBeGreaterThan(0);
    expect(spinAnims[0], 'spin glyph must carry a running spin animation').not.toBe('none');
    expect(spinAnims[0]).not.toBe('');
  });
});

// ── RefreshButton 800 ms post-loading cooldown — double-animation guard ──────
//
// Fix (2026-06-28): a per-instance cooldown (800 ms after the spinner stops)
// gates the symbolTickCount subscriber, so a tick landing right after a manual
// Refresh does not pulse the button a second time. Checked in-page with the
// log: a tick inside the cooldown produces no class transition; after the
// cooldown expires the same tick does pulse.

test.describe('RefreshButton — 800 ms post-loading cooldown', () => {
  test.setTimeout(60_000);

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(30_000);
    await ensureJwtWithBrowser(browser);
  });

  /** @param {import('@playwright/test').Page} page */
  async function runCooldownTest(page) {
    await seedAuth(page, _sharedJwt);
    await mockBookPage(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 90_000 });
    await page.locator('.ag-row').first().waitFor({ state: 'visible', timeout: 30_000 });
    const refreshBtn = await waitForRefreshIdle(page);
    await recordRefreshButton(page);

    await refreshBtn.click();
    await expect(refreshBtn).not.toHaveClass(/rf-spinning/, { timeout: 15_000 });

    // Everything below runs in-page so the cooldown is measured against the
    // same clock that stamps the spinner stop and the tick-class log.
    const result = await page.evaluate(() => new Promise((resolve, reject) => {
      const stores = window.__stores;
      if (!stores?.symbolTickCount) return reject(new Error('window.__stores.symbolTickCount not exposed'));
      const log = window.__rfLog;
      const firstSpin = log.findIndex((e) => /rf-spinning/.test(e.cls));
      if (firstSpin < 0) return reject(new Error('spinner never observed'));
      const stopEntry = log.slice(firstSpin + 1).find((e) => !/rf-spinning/.test(e.cls));
      if (!stopEntry) return reject(new Error('spinner never stopped'));
      const tStop = stopEntry.t;
      const pulsesAfter = (from, to) => window.__rfLog.filter(
        (e) => /rf-tick-[ab]/.test(e.cls) && e.t > from && e.t < to).length;
      const at = (t, fn) => setTimeout(fn, Math.max(0, t - performance.now()));
      // Tick inside the cooldown (100 ms after the spinner stop).
      at(tStop + 100, () => stores.symbolTickCount.update((n) => n + 1));
      // Read the negative window at tStop + 600, still inside the 800 ms cooldown.
      at(tStop + 600, () => {
        const duringCooldown = pulsesAfter(tStop, tStop + 800);
        // The same tick after the cooldown (900 ms) must pulse.
        at(tStop + 900, () => stores.symbolTickCount.update((n) => n + 1));
        at(tStop + 1_400, () => resolve({
          duringCooldown,
          afterCooldown: pulsesAfter(tStop + 900, tStop + 1_400),
        }));
      });
    }));

    expect(result.duringCooldown,
      'rf-tick-a / rf-tick-b appeared inside the 800 ms cooldown — cooldown not working'
    ).toBe(0);
    expect(result.afterCooldown,
      'rf-tick-a / rf-tick-b did NOT appear after cooldown expired — pulse broken'
    ).toBeGreaterThan(0);
    console.log('[cooldown] confirmed: no tick pulse inside the cooldown, pulse resumes after it');
  }

  test('chromium-desktop: no rf-tick-rotate during 800 ms cooldown on /pulse', async ({ page }, testInfo) => {
    // Desktop-named measurement: the mobile-portrait project runs the 390px contract below instead.
    if (testInfo.project.name !== 'chromium-desktop') return;
    await runCooldownTest(page);
  });

  test('chromium-mobile: 390×844 — same cooldown contract', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await runCooldownTest(page);
  });
});

// ── Primary-before-secondary fetch ordering ─────────────────────────────────
//
// Each page classifies its data fetches as PRIMARY (drives the main grids)
// vs SECONDARY (deferred via setTimeout(0)). The primary request must be
// issued no later than the secondary one.

/**
 * Hook page.on('request') and record the FIRST request matching each regex.
 * @param {import('@playwright/test').Page} page
 * @param {RegExp} primaryRe
 * @param {RegExp} secondaryRe
 */
function watchRequestOrder(page, primaryRe, secondaryRe) {
  /** @type {{ tFirstPrimary: number, tFirstSecondary: number,
   *           urlPrimary: string, urlSecondary: string }} */
  const obs = { tFirstPrimary: 0, tFirstSecondary: 0, urlPrimary: '', urlSecondary: '' };
  page.on('request', (req) => {
    const url = req.url();
    const t = Date.now();
    if (!obs.tFirstPrimary && primaryRe.test(url)) {
      obs.tFirstPrimary = t;
      obs.urlPrimary = url;
    }
    if (!obs.tFirstSecondary && secondaryRe.test(url)) {
      obs.tFirstSecondary = t;
      obs.urlSecondary = url;
    }
  });
  return obs;
}

/**
 * @param {{ tFirstPrimary:number, tFirstSecondary:number,
 *           urlPrimary:string, urlSecondary:string }} obs
 * @param {string} label
 */
function assertOrdering(obs, label) {
  console.log(`[order:${label}] primary="${obs.urlPrimary}" @${obs.tFirstPrimary}`);
  console.log(`[order:${label}] secondary="${obs.urlSecondary}" @${obs.tFirstSecondary}`);
  expect(obs.tFirstPrimary,
    `${label}: primary request was never observed`
  ).toBeGreaterThan(0);
  expect(obs.tFirstSecondary,
    `${label}: secondary request was never observed (didn't load within window)`
  ).toBeGreaterThan(0);
  // 50 ms tolerance: both can be scheduled in the same task boundary.
  expect(obs.tFirstSecondary + 50,
    `${label}: secondary fired before primary — defer pattern broken`
  ).toBeGreaterThanOrEqual(obs.tFirstPrimary);
}

test.describe('Primary-before-secondary fetch ordering', () => {
  test.setTimeout(120_000);

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(60_000);
    await ensureJwtWithBrowser(browser);
  });

  /**
   * @param {import('@playwright/test').Page} page
   * @param {{ path:string, primaryRe:RegExp, secondaryRe:RegExp, label:string,
   *           mock:(page: import('@playwright/test').Page) => Promise<void> }} opts
   */
  async function runOrderingTest(page, opts) {
    await seedAuth(page, _sharedJwt);
    await opts.mock(page);
    const obs = watchRequestOrder(page, opts.primaryRe, opts.secondaryRe);
    await page.goto(opts.path, { waitUntil: 'domcontentloaded', timeout: 90_000 });
    // Requests are observed at issue time, so no response wait is needed; the
    // poll only bounds how long the deferred secondary may take to be issued.
    await expect.poll(() => obs.tFirstPrimary > 0 && obs.tFirstSecondary > 0,
      { timeout: 25_000 }).toBe(true);
    assertOrdering(obs, opts.label);
  }

  test('/dashboard — loadHero positions before equity + nav', async ({ page }) => {
    await runOrderingTest(page, {
      path: '/dashboard',
      primaryRe: /\/api\/positions(\/|\?)/,
      secondaryRe: /\/api\/(charts\/intraday-equity|nav\/latest)/,
      label: '/dashboard',
      mock: mockBookPage,
    });
  });

  test('/dashboard mobile — same ordering on 390×844', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await runOrderingTest(page, {
      path: '/dashboard',
      primaryRe: /\/api\/positions(\/|\?)/,
      secondaryRe: /\/api\/(charts\/intraday-equity|nav\/latest)/,
      label: '/dashboard-mobile',
      mock: mockBookPage,
    });
  });

  test('/admin/derivatives — positions before hedge-proxies', async ({ page }) => {
    await runOrderingTest(page, {
      path: '/admin/derivatives',
      primaryRe: /\/api\/positions(\/|\?)/,
      secondaryRe: /\/api\/admin\/hedge-proxies/,
      label: '/admin/derivatives',
      mock: mockDerivativesPage,
    });
  });

  test('/admin/derivatives mobile — same ordering on 390×844', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await runOrderingTest(page, {
      path: '/admin/derivatives',
      primaryRe: /\/api\/positions(\/|\?)/,
      secondaryRe: /\/api\/admin\/hedge-proxies/,
      label: '/admin/derivatives-mobile',
      mock: mockDerivativesPage,
    });
  });

  test('/admin/settings — settings list before watchlists', async ({ page }) => {
    // whoami (pinEnvironment) grants manage_settings, so the settings list
    // renders for the test operator and the access-denied state never shows.
    await runOrderingTest(page, {
      path: '/admin/settings',
      primaryRe: /\/api\/admin\/settings(\/|\?)/,
      secondaryRe: /\/api\/watchlist(\/|\?)/,
      label: '/admin/settings',
      mock: async (p) => {
        await mockBookPage(p);
        await p.route('**/api/admin/settings**', (route) => route.fulfill({
          status: 200, contentType: 'application/json', body: JSON.stringify({}),
        }));
      },
    });
    await expect(page.getByText('Access denied')).toHaveCount(0);
  });
});
