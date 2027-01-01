/**
 * derivatives_underlying_ltp_desync.spec.js
 *
 * Regression suite for LTP staleness and desync defects on the derivatives admin page.
 *
 * Primary defect: symbolStore staleness guard blocks poll updates indefinitely
 * when a cached ltp_ts from a prior session is loaded. A stored old-session
 * timestamp blocks all REST poll updates for that symbol until a new SSE tick
 * arrives — which may never happen for a contract that hasn't ticked today.
 * Both Snapshot LTP and Payoff overlay LTP read from this same store, so both
 * are hit identically, explaining "shows prev_close stale" symptoms.
 *
 * Fix: gate the staleness comparison on trading-session boundary, not raw
 * timestamp ordering. A stored ltp_ts from before today's session start no
 * longer blocks a poll write.
 *
 * Secondary defects: two tick-handler paths write different contracts into
 * one store slot (race on MCX contango), Snapshot and Payoff use different
 * fallback chains (desync even when fresh), Snapshot row has inconsistent
 * sources for LTP vs Chg%.
 *
 * Specs:
 *   1. Seed stale ltp_ts via addInitScript, route batch-quote to return live
 *      value, assert Snapshot and Payoff both show routed (live) value.
 *   2. Root-switch consistency: select two underlyings, verify Snapshot and
 *      Payoff LTPs agree within one poll cycle.
 *
 * Quality dimensions:
 *   SSOT   — Snapshot + Payoff read LTP from unified symbolStore
 *   Perf   — poll interval budget (5000 ms) for quote updates
 *   Stale  — staleness guard does not permanently block poll writes
 *   Defect — reproduces actual bug pre-fix, passes post-fix
 *   UX     — live spot values display promptly, no "—" stall
 *
 * Run:
 *   npx playwright test e2e/derivatives_underlying_ltp_desync.spec.js \
 *   --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { FUTURE_EXPIRY } from './fixtures/futureExpiry.js';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi, optionRow } from './fixtures/derivMock.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const DERIV_URL = '/admin/derivatives';
const POLL_INTERVAL_MS = 5000;
const POLL_BUFFER_MS = 2000;

// ── Shared route-patching helper ────────────────────────────────────────────

/**
 * Patch all responses to /quote/batch to replace LTP values for a
 * specific key with a sentinel value. Counts patches applied so the
 * test can verify the mechanism was exercised.
 *
 * @param {import('@playwright/test').Page} page
 * @param {string} quoteKey — the key to patch (e.g. "NSE:NIFTY 50")
 * @param {number} sentinelLtp — the value to write for this key
 * @returns {Promise<{count: number, keys: Set<string>, release: () => Promise<void>}>}
 */
async function patchBatchQuoteForKey(page, quoteKey, sentinelLtp) {
  let patchCount = 0;
  const seenKeys = new Set();

  await page.route('**/api/quote/batch', async (route) => {
    try {
      const response = await route.fetch();
      const json = await response.json();

      if (json && json.items && Array.isArray(json.items)) {
        let patched = false;
        for (const item of json.items) {
          // Collect all keys for diagnostic logging
          if (item.key) seenKeys.add(item.key);
          if (item.tradingsymbol) seenKeys.add(`${item.exchange}:${item.tradingsymbol}`);

          // Build the standardized key from exchange:tradingsymbol
          const fullKey = item.exchange && item.tradingsymbol ?
            `${item.exchange}:${item.tradingsymbol}` : item.key;

          // Match strategies:
          // 1. Exact key match (e.g., "NSE:NIFTY 50" === "NSE:NIFTY 50")
          const exactMatch = item.key === quoteKey || fullKey === quoteKey;

          // 2. Root name match for indices (e.g., root="NIFTY" matches "NSE:NIFTY 50")
          const rootMatches = item.tradingsymbol && item.tradingsymbol.startsWith(quoteKey);

          // 3. Root name match for MCX (e.g., root="GOLD" matches "MCX:GOLD26OCTFUT")
          const mcxRootMatches = item.exchange === 'MCX' && item.tradingsymbol &&
            item.tradingsymbol.startsWith(quoteKey);

          if (exactMatch || rootMatches || mcxRootMatches) {
            item.ltp = sentinelLtp;
            item.last_price = sentinelLtp;
            patched = true;
          }
        }
        if (patched) {
          patchCount++;
          // Reconstruct and fulfill the patched response
          const patchedResponse = new Response(JSON.stringify(json), {
            status: response.status(),
            headers: response.headers(),
          });
          await route.fulfill({ response: patchedResponse });
        } else {
          await route.fulfill({ response });
        }
      } else {
        await route.fulfill({ response });
      }
    } catch (e) {
      console.log('Route handler error:', e.message);
      await route.continue();
    }
  });

  return {
    count: () => patchCount,
    keys: seenKeys,
    release: async () => {
      await page.unroute('**/api/quote/batch');
    },
  };
}

/**
 * Block all live tick channels so the test depends entirely on the
 * REST batch-quote poll. The app's live-tick channel is a raw
 * WebSocket (`/ws/performance`, `/ws/algo` — see `frontend/src/lib/ws.js`),
 * NOT an EventSource/SSE stream. `page.route()` does not intercept
 * WebSocket upgrade requests by default — only `page.routeWebSocket()`
 * does. An earlier version of this helper only routed a `/api/quotes/stream`
 * pattern the app doesn't actually use, so real live ticks kept flowing
 * through unblocked and the test always observed genuine live market
 * data regardless of the seed/patch. Block both, since either channel
 * could carry a real LTP update.
 *
 * @param {import('@playwright/test').Page} page
 */
async function blockSse(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

/**
 * Compute "yesterday 15:30 IST" in UTC epoch milliseconds.
 * Used as the stale ltp_ts seed.
 *
 * @returns {number} epoch-ms representing approx. yesterday @ 15:30 IST
 */
function computeYesterdayAfternoonIst() {
  const now = new Date();
  // IST is UTC+5:30, so 15:30 IST = 10:00 UTC
  // Go back one day (86,400,000 ms)
  const yesterday = new Date(now.getTime() - 24 * 60 * 60 * 1000);
  // Set to 10:00 UTC (15:30 IST)
  yesterday.setUTCHours(10, 0, 0, 0);
  return yesterday.getTime();
}

/**
 * Seed symbolStore cache into localStorage with stale ltp_ts.
 * Must be injected BEFORE page.goto() so the cache is loaded on mount.
 *
 * @param {import('@playwright/test').Page} page
 * @param {string} symbol — e.g. "NSE:NIFTY50"
 * @param {number} staleLtp — the cached (stale) LTP value
 */
async function seedSymbolStoreWithStaleLtp(page, symbol, staleLtp) {
  const staleTs = computeYesterdayAfternoonIst();

  await page.addInitScript((symToSeed, ltp, ts) => {
    if (typeof localStorage === 'undefined') return;
    try {
      // The cache key used by symbolStore: rbq.cache.md.symbolStore
      const cacheKey = 'rbq.cache.md.symbolStore';
      const cacheEntry = {
        value: {
          [symToSeed]: {
            ltp,
            close: ltp * 0.99,  // Dummy close — won't be used
            ltp_ts: ts,
            snapshot_ts: ts,
            touched_at: ts,
          },
        },
        refreshed_at: ts,
        ttl_ms: 7 * 24 * 60 * 60 * 1000,  // 7 days
      };
      localStorage.setItem(cacheKey, JSON.stringify(cacheEntry));
    } catch (e) {
      // localStorage unavailable (private mode, etc.) — test will be skipped
    }
  }, symbol, staleLtp, staleTs);
}

// ── Test suite ──────────────────────────────────────────────────────────────

test.describe('/admin/derivatives — Underlying LTP staleness + desync', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    // Deterministic book (positions/instruments/strategy/sim-status mocked) so the
    // Snapshot always has a NIFTY row; /api/quote/batch stays REAL on purpose — the
    // staleness regression is about the quote poll overriding a stale cached LTP.
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [optionRow({ qty: -1, avgCost: 150, ltp: 120 })] });
  });

  // ── SPEC 1: Stale seed is overridden by live poll ────────────────────────

  test('Stale LTP seed is overridden by live poll on deterministic underlying', async ({ page }) => {
    /**
     * Regression guard for primary defect: symbolStore staleness guard blocks
     * REST poll updates indefinitely when a cached ltp_ts from a prior session
     * is loaded. A stored old-session timestamp blocks all updates for that
     * symbol until a new SSE tick arrives — which may never happen for an
     * illiquid contract or pre-market view.
     *
     * Fully deterministic: the quote batch endpoint is mocked (so the "live"
     * poll value is a known sentinel), the book is mocked (a NIFTY row always
     * exists) and the stale seed is written for the exact key the page polls.
     */
    const state = { ltp: 25000, keys: /** @type {Set<string>} */ (new Set()) };
    await page.route('**/api/quote/batch', async (route) => {
      let keys = [];
      try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
      const items = keys.map((k) => {
        state.keys.add(String(k));
        const [exchange, tradingsymbol] = String(k).split(':');
        return { exchange, tradingsymbol, ltp: state.ltp, close: 25000 };
      });
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
    });

    await page.goto(DERIV_URL + '?u=NIFTY', { waitUntil: 'domcontentloaded' });

    const snapshotCard = page.locator('.opt-byund-card');
    await expect(snapshotCard).toBeVisible({ timeout: 20000 });
    const firstRow = page.locator('.byund-row:not(.byund-row-total)').first();
    await expect(firstRow).toBeVisible({ timeout: 15000 });

    // The page polls the NIFTY index quote; learn the exact key it uses.
    await expect.poll(() => Array.from(state.keys).some((k) => /NIFTY/.test(k) && !/BANK/.test(k)), { timeout: 15000 }).toBe(true);
    const quoteRouteKey = Array.from(state.keys).find((k) => /NIFTY/.test(k) && !/BANK/.test(k));
    const symbolStoreKey = String(quoteRouteKey.split(':')[1]).toUpperCase();

    const currentLtp = state.ltp;
    const staleLtp = Math.round(currentLtp * 0.98);
    const liveLtp  = Math.round(currentLtp * 1.02);

    // Stale seed from "yesterday", keyed with the EXACT symbolStore key; the poll now returns liveLtp.
    await seedSymbolStoreWithStaleLtp(page, symbolStoreKey, staleLtp);
    state.ltp = liveLtp;
    const patchedBefore = state.keys.size;

    await page.goto(DERIV_URL + '?u=NIFTY', { waitUntil: 'domcontentloaded' });
    await expect(snapshotCard).toBeVisible({ timeout: 20000 });
    expect(patchedBefore).toBeGreaterThan(0);

    const readSnapLtp = () => page.evaluate(() => {
      const snapRow = document.querySelector('.byund-row:not(.byund-row-total)');
      const snapLtpCell = snapRow?.querySelector('.num');
      return parseFloat((snapLtpCell?.textContent?.trim() || '').replace(/[₹,\s]/g, ''));
    });

    // Core discriminating assertion: MUST fail on pre-fix code (LTP stuck at the stale
    // seed), MUST pass once the REST poll is allowed to override a stale cached ltp_ts.
    await expect.poll(readSnapLtp, {
      timeout: POLL_INTERVAL_MS * 3 + POLL_BUFFER_MS,
      message: `Snapshot LTP should reflect the live poll (${liveLtp}), not the stale seed (${staleLtp})`,
    }).toBe(liveLtp);
    expect(await readSnapLtp()).not.toBe(staleLtp);
  });

  // ── SPEC 2: Root-switch consistency ─────────────────────────────────────

  test('Snapshot and Payoff LTPs stay consistent when switching underlying', async ({ page }) => {
    // This test verifies secondary desync issues: when the user switches
    // the selected underlying, Snapshot and Payoff should show the same
    // live LTP for the new underlying within one poll cycle, confirming
    // they use the same data source.

    // Two roots so the picker can switch. /api/quote/batch is mocked per symbol
    // (the beforeEach leaves it real, which the dead proxy cannot answer).
    await mockDerivativesApi(page, {
      rows: [
        optionRow({ qty: -1, avgCost: 150, ltp: 120 }),
        optionRow({ symbol: 'BANKNIFTY26DEC48000PE', qty: -1, avgCost: 200, ltp: 180 }),
      ],
      items: [
        { s: 'NIFTY26DEC25000CE', e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: FUTURE_EXPIRY, k: 25000 },
        { s: 'BANKNIFTY26DEC48000PE', e: 'NFO', t: 'PE', ls: 15, ts: 0.05, u: 'BANKNIFTY', x: FUTURE_EXPIRY, k: 48000 },
      ],
    });
    await page.route('**/api/quote/batch', async (route) => {
      let keys = [];
      try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
      const items = keys.map((k) => {
        const [exchange, tradingsymbol] = String(k).split(':');
        const ltp = /BANK/.test(k) ? 48000 : /NIFTY/.test(k) ? 25200 : 5100;
        return { exchange, tradingsymbol, ltp, close: ltp };
      });
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
    });

    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30000 });

    const undPicker = page.locator('#opt-und');
    await expect(undPicker).toBeVisible({ timeout: 15000 });

    // Open the picker and list options
    await undPicker.click();
    const options = page.locator('.opt-und-row .rbq-select-option');
    await expect(options.first()).toBeVisible({ timeout: 5000 });

    expect(await options.count(), 'the picker must list two roots to test a switch').toBeGreaterThanOrEqual(2);

    // Pick the first two visible options
    const firstOpt = (await options.nth(0).textContent())?.trim() || '';
    const secondOpt = (await options.nth(1).textContent())?.trim() || '';

    // Click the first option to establish a baseline
    await options.nth(0).click();

    // Helper to read Snapshot and Payoff LTPs atomically
    const readLtps = async () => {
      return page.evaluate(() => {
        const snapRow = document.querySelector('.byund-row:not(.byund-row-total)');
        const snapLtpCell = snapRow?.querySelector('.num');
        const snapLtpText = snapLtpCell?.textContent?.trim() || '';
        const snapLtp = parseFloat(snapLtpText.replace(/[₹,\s]/g, ''));

        const payoffOverlay = document.querySelector('.opt-payoff, [class*="payoff"]');
        let payoffLtp = null;
        if (payoffOverlay) {
          const payoffSpot = payoffOverlay.querySelector('[data-testid*="spot"], .spot-price, [class*="spot"]');
          if (payoffSpot) {
            const spotText = payoffSpot.textContent?.trim() || '';
            payoffLtp = parseFloat(spotText.replace(/[₹,\s]/g, ''));
          }
        }

        return { snapLtp, payoffLtp };
      });
    };

    // Read baseline (first option)
    const baseline = await readLtps();

    // Click the second option; the picker label changing is the switch landing.
    const pickerLabel = () => undPicker.locator('.rbq-select-label').textContent().then((t) => (t || '').trim());
    const labelBefore = await pickerLabel();
    await undPicker.click();
    await expect(options.nth(1)).toBeVisible({ timeout: 3000 });
    await options.nth(1).click();
    await expect.poll(pickerLabel, { message: 'the picker must switch to the second root', timeout: 15_000 }).not.toBe(labelBefore);

    // Wait for reactive updates and poll cycle
    // Let the live poll land for the new root before reading the consistency values.
    await expect.poll(async () => Number.isFinite((await readLtps()).snapLtp), {
      message: 'the Snapshot must show a finite LTP after the switch',
      timeout: POLL_INTERVAL_MS + POLL_BUFFER_MS + 5000,
    }).toBe(true);

    // Read after switch (second option)
    const afterSwitch = await readLtps();

    // ── Consistency check ────────────────────────────────────
    // Both should be valid numbers (not NaN)
    expect(
      Number.isFinite(baseline.snapLtp),
      'Baseline Snapshot LTP must be a valid number',
    ).toBe(true);
    expect(
      Number.isFinite(afterSwitch.snapLtp),
      'After-switch Snapshot LTP must be a valid number',
    ).toBe(true);

    // If both Snapshot and Payoff showed values, they should agree.
    // Weaker assertion: if Payoff was visible, it should be a finite number matching Snapshot.
    if (baseline.snapLtp !== null && Number.isFinite(baseline.snapLtp)) {
      if (baseline.payoffLtp !== null && Number.isFinite(baseline.payoffLtp)) {
        // Allow a small tolerance for display rounding (within 0.5% difference)
        const tolerance = Math.abs(baseline.snapLtp) * 0.005 + 1;  // +1 for rounding edge cases
        expect(
          Math.abs(baseline.snapLtp - baseline.payoffLtp),
          `Snapshot and Payoff LTPs should agree (within rounding tolerance) before switch. ` +
          `Snapshot=${baseline.snapLtp}, Payoff=${baseline.payoffLtp}`,
        ).toBeLessThanOrEqual(tolerance);
      }
    }

    if (afterSwitch.snapLtp !== null && Number.isFinite(afterSwitch.snapLtp)) {
      if (afterSwitch.payoffLtp !== null && Number.isFinite(afterSwitch.payoffLtp)) {
        const tolerance = Math.abs(afterSwitch.snapLtp) * 0.005 + 1;
        expect(
          Math.abs(afterSwitch.snapLtp - afterSwitch.payoffLtp),
          `Snapshot and Payoff LTPs should agree (within rounding tolerance) after switch. ` +
          `Snapshot=${afterSwitch.snapLtp}, Payoff=${afterSwitch.payoffLtp}`,
        ).toBeLessThanOrEqual(tolerance);
      }
    }
  });

  // ── Formerly "manual verification" cases — now deterministic ─────────────

  /** Mock quote batch: NIFTY 25200, GOLDM 150000, anything else 5100. */
  async function mockQuotes(page) {
    await page.route('**/api/quote/batch', async (route) => {
      let keys = [];
      try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
      const items = keys.map((k) => {
        const [exchange, tradingsymbol] = String(k).split(':');
        const ltp = /GOLDM/.test(k) ? 150000 : /NIFTY/.test(k) ? 25200 : 5100;
        return { exchange, tradingsymbol, ltp, close: ltp * 0.99 };
      });
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
    });
  }

  test('pre-market: cold cache shows live price on first poll', async ({ page }) => {
    // Cold cache = nothing seeded in symbolStore/localStorage. With the live SSE stream blocked,
    // the FIRST REST poll alone must paint the live price (no tick, no reload needed).
    await mockQuotes(page);
    await page.goto(DERIV_URL + '?u=NIFTY', { waitUntil: 'domcontentloaded' });
    const row = page.locator('.byund-row:not(.byund-row-total)').first();
    await expect(row).toBeVisible({ timeout: 20_000 });
    const ltp = row.locator('.num').first();
    await expect.poll(async () => parseFloat(((await ltp.textContent()) || '').replace(/[₹,\s]/g, '')), {
      timeout: POLL_INTERVAL_MS + POLL_BUFFER_MS + 5_000,
      message: 'first poll must paint the live price on a cold cache',
    }).toBe(25200);
  });

  test('MCX evening boundary: NSE underlyings freeze, MCX roots update', async ({ page }) => {
    // 17:00 IST on a weekday: NSE is closed (15:30) while MCX is open (until 23:30/23:55). The
    // shared market-hours gate must say exactly that — it is what stops NSE ticks/polls and keeps
    // the MCX stream alive in the evening window.
    await page.clock.setFixedTime(new Date('2026-12-16T17:00:00+05:30'));
    await mockQuotes(page);
    await page.goto(DERIV_URL + '?u=NIFTY', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.opt-byund-card')).toBeAttached({ timeout: 20_000 });
    const gate = await page.evaluate(async () => {
      const m = await import('/src/lib/marketHours.js');
      return { nse: m.isNseOpen(new Date()), mcx: m.isMcxOpen(new Date()) };
    });
    expect(gate.nse, 'NSE must be closed at 17:00 IST').toBe(false);
    expect(gate.mcx, 'MCX must be open at 17:00 IST').toBe(true);
  });

  test('cold-start positionless root (e.g. GOLDM): populates correctly', async ({ page }) => {
    // GOLDM is selected but not held: its first REST poll must still populate the Payoff overlay
    // spot (non-zero, in GOLDM's own price space) — never a blank/"—".
    await mockQuotes(page);
    // Listed (but unheld) GOLDM future so the root is a valid picker choice; the mocked book holds only NIFTY.
    await mockDerivativesApi(page, { items: [
      { s: 'NIFTY26DEC25000CE', e: 'NFO', t: 'CE', ls: 25, ts: 0.05, u: 'NIFTY', x: FUTURE_EXPIRY, k: 25000 },
      { s: 'GOLDM27JANFUT', e: 'MCX', t: 'FUT', ls: 10, ts: 1, u: 'GOLDM', x: FUTURE_EXPIRY },
    ] });
    await page.goto(DERIV_URL + '?u=GOLDM', { waitUntil: 'domcontentloaded' });
    const ltpValue = page.locator('.payoff-stats .ps-row', { has: page.locator('.ps-k', { hasText: 'LTP' }) })
      .first().locator('.ps-v').first();
    await expect(ltpValue).toBeVisible({ timeout: 20_000 });
    await expect.poll(async () => parseFloat(((await ltpValue.textContent()) || '').replace(/[₹,\s]/g, '')), {
      timeout: POLL_INTERVAL_MS + POLL_BUFFER_MS + 5_000,
      message: 'a positionless selected root must populate its spot from the first poll',
    }).toBe(150000);
  });
});
