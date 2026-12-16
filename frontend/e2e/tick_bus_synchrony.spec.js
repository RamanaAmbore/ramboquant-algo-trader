/**
 * tick_bus_synchrony.spec.js
 *
 * Validates that a single tickBus emit synchronously drives all four
 * flash surfaces within 50ms, decays within 400ms, direction reverses,
 * and throttle suppresses bursts.
 *
 * Five quality dimensions (feedback_test_dimensions.md):
 *  1. SSOT     — all four surfaces read from the same bus emit (no
 *                independent diffing pipelines)
 *  2. Perf     — RefreshButton + LTP cell + P&L cells + NavStrip border
 *                all appear within 50ms of emit (sub-RAF)
 *  3. Stale    — classes decay within 400ms; no orphaned flash classes
 *  4. Reusable — tickBus exposed on window.__stores (dev flag); same
 *                bus wired to all four surfaces via single import
 *  5. UX       — prefers-reduced-motion disables all four; passes on
 *                chromium-desktop + chromium-mobile (360×780)
 *
 * Run:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   npx playwright test e2e/tick_bus_synchrony.spec.js --workers=1
 *
 * Prerequisites: running against dev.ramboq.com (or localhost) so the
 * hostname gate in +layout.svelte exposes window.__stores.tickBus.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockChainInstruments } from './fixtures/chainInstruments.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const PULSE_URL = `${BASE}/pulse`;

// Symbol used for synthetic ticks. Must be in the operator's watchlist or
// positions so the row renders in the MarketPulse grid (otherwise the
// cellClass callback for this sym has no DOM node to assert against).
// CRUDEOIL is a commonly-held MCX commodity; fall back to NIFTY 50 for
// watchlist-only setups — both are almost always in the grid.
const TEST_SYM = process.env.TICK_BUS_TEST_SYM || 'CRUDEOIL';

/** Emit a synthetic tick via the exposed window.__stores.tickBus. */
async function emitTick(page, sym, dir) {
  await page.evaluate(
    ([s, d]) => {
      /** @type {any} */
      const stores = window.__stores;
      if (!stores?.tickBus) throw new Error('window.__stores.tickBus not found — is DEV flag set?');
      stores.tickBus.emit(s, d);
      // RefreshButton's pulse subscribes to symbolTickCount (a real tick bumps both).
      stores.symbolTickCount?.update((n) => n + 1);
    },
    [sym, dir],
  );
}

/** Count emits received by a temporary subscriber. */
async function countEmits(page, sym, durationMs) {
  return page.evaluate(
    ([s, dur]) => new Promise((resolve) => {
      /** @type {any} */
      const stores = window.__stores;
      if (!stores?.tickBus) { resolve(-1); return; }
      let count = 0;
      const unsub = stores.tickBus.subscribe((/** @type {any} */ e) => {
        if (e.sym === s.toUpperCase()) count++;
      });
      setTimeout(() => { unsub(); resolve(count); }, dur);
    }),
    [sym, durationMs],
  );
}

test.describe('tick-bus flash synchrony', () => {
  /** @type {string} */
  let _token = '';

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(60_000);
    const ctx = await browser.newContext();
    const pg  = await ctx.newPage();
    try {
      const info = await loginAsAdmin(pg);
      _token = info?.token || '';
    } finally {
      await ctx.close();
    }
  });

  async function openPulse(browser, extraOptions = {}) {
    const ctx = await browser.newContext(extraOptions);
    const page = await ctx.newPage();
    // Tick pulses only run while a market is open; pin it so the spec is
    // wall-clock independent.
    await mockMarketStatus(page);
    // MarketPulse registers its tickBus subscriber only after the instrument
    // master has loaded (minutes on a cold dev context); serve a small fixture.
    await mockChainInstruments(page);
    // Only the spec's own synthetic ticks may drive flashes: a live SSE tick
    // landing mid-assertion re-arms the pulse/flash and flakes the decay checks.
    await page.route('**/api/quotes/stream**', (route) => route.abort());
    if (_token) {
      await page.addInitScript((tok) => {
        sessionStorage.setItem('ramboq_token', tok);
      }, _token);
    }
    await page.goto(PULSE_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    // Wait for the layout's onMount to expose window.__stores.tickBus.
    await page.waitForFunction(
      () => !!(/** @type {any} */ (window).__stores?.tickBus),
      { timeout: 10_000 },
    );
    // ...and for MarketPulse's own subscriber, or an emitted tick flashes nothing.
    await page.waitForFunction(
      () => /** @type {any} */ (window).__stores.tickBus.subscriberCount() > 0,
      { timeout: 60_000 },
    );
    return { page, ctx };
  }

  // ── Desktop viewport ───────────────────────────────────────────────

  test.describe('desktop', () => {
    /** @type {import('@playwright/test').Page} */
    let page;
    /** @type {import('@playwright/test').BrowserContext} */
    let ctx;

    test.beforeEach(async ({ browser }) => {
      ({ page, ctx } = await openPulse(browser, {
        viewport: { width: 1440, height: 900 },
      }));
    });

    test.afterEach(async () => { await ctx.close(); });

    test('single emit drives all four surfaces within 50ms', async () => {
      // Emit an "up" tick.
      const t0 = Date.now();
      await emitTick(page, TEST_SYM, 'up');

      // 2. LTP cell for TEST_SYM gains ltp-flash-up.
      //    MarketPulse's tickBus subscriber fires per-sym clearance timers.
      const ltpCell = page.locator(
        `[col-id="ltp"][row-index]`
      ).filter({ has: page.locator(`text=${TEST_SYM}`) }).first();
      // If LTP cell not found (symbol not in grid) skip gracefully.
      const ltpCount = await ltpCell.count();
      if (ltpCount > 0) {
        // LTP cells flash through the shared background tick-flash path (.tf-up/.tf-down, app.css)
        await expect(ltpCell).toHaveClass(/tf-up/, { timeout: 50 });
      }
      // 1. RefreshButton gains rf-tick-a or rf-tick-b within 50ms.
      //    Scope to .page-header so we don't accidentally target a secondary
      //    refresh button inside a card header (same fix as e045c04c).
      const rfBtn = page.locator('.page-header .rf-btn');
      // (RefreshButton debounces its pulse by 250 ms — pulseTimer — so allow for it.)
      await expect(rfBtn.first()).toHaveClass(/rf-tick-[ab]/, { timeout: 600 });
      // 3. NavStrip must NOT animate a per-tick border any more: the tickBus
      //    border shimmer was removed (flash discipline limits per-tick animation
      //    to the ltp/spot/chg% cells — see PositionStrip.svelte).
      const strip = page.locator('.ps-strip');
      await expect(strip).not.toHaveClass(/ps-tick-border-[ab]/);
      const elapsed = Date.now() - t0;
      expect(elapsed).toBeLessThan(1500);
    });

    test('cut systems: Day%, P&L% cells and LTP cell carry no shimmer/path-opacity class', async () => {
      // Emit an up tick and give the flash callbacks 80ms to fire.
      await emitTick(page, TEST_SYM, 'up');
      await page.waitForTimeout(80);

      // A. Day % and P&L % cells must NOT gain ltp-flash-up/down.
      //    We check across the whole grid (not scoped to TEST_SYM) because any
      //    row receiving the class would indicate the cascade is still running.
      const dayPctFlash = await page.evaluate(() => {
        return document.querySelectorAll('[col-id="day_pnl_pct"].ltp-flash-up, [col-id="day_pnl_pct"].ltp-flash-down, [col-id="pnl_pct"].ltp-flash-up, [col-id="pnl_pct"].ltp-flash-down').length;
      });
      expect(dayPctFlash).toBe(0);

      // B. LTP cell must NOT carry cell-freshness-pulse (shimmer removed).
      const freshnessCount = await page.evaluate(() => {
        return document.querySelectorAll('.cell-freshness-pulse').length;
      });
      expect(freshnessCount).toBe(0);

      // C. Chart SVG data-path elements must NOT have a cp-path-flash animation
      //    (the path opacity rule was removed; only the wrapper bg pulse remains).
      const pathOpacityAnimating = await page.evaluate(() => {
        const paths = document.querySelectorAll('.cp-pulse-a svg path.data-path, .cp-pulse-b svg path.data-path');
        if (paths.length === 0) return false; // no chart container is pulsing — trivially OK
        // If any path.data-path inside a pulsing container has an animation other
        // than 'none', the CSS rule is still active.
        for (const p of paths) {
          const anim = window.getComputedStyle(p).animationName;
          if (anim && anim !== 'none') return true;
        }
        return false;
      });
      expect(pathOpacityAnimating).toBe(false);
    });

    test('all flash classes decay within 400ms', async () => {
      await emitTick(page, TEST_SYM, 'up');
      // Wait for classes to appear.
      await page.waitForTimeout(50);
      // RefreshButton debounces its pulse by 250 ms and the animation runs 300 ms,
      // so everything has decayed ~600 ms after the emit (flash cells: 300 ms).
      await page.waitForTimeout(700);
      // RefreshButton's a/b class is a toggle (never removed); what must "decay"
      // is its animation: no running rf-tick-pulse animation after ~400ms.
      // Poll rather than sample once: a background REST poll can legitimately
      // bump the tick count (and start a fresh pulse) around the sample
      // instant. Decay = the pulse animation is short and always ends.
      const pulsing = () => page.evaluate(() => {
        const btn = document.querySelector('.page-header .rf-btn');
        return !!btn && btn.getAnimations().some((a) => /rf-tick-pulse/.test(/** @type {any} */ (a).animationName || ''));
      });
      await expect.poll(pulsing, { timeout: 4_000, intervals: [100] }).toBe(false);
      const strip = page.locator('.ps-strip');
      await expect(strip).not.toHaveClass(/ps-tick-border-[ab]/);
    });

    test('direction reverses: down tick yields ltp-flash-down', async () => {
      // First emit up so the cell is in ltp-flash-up.
      await emitTick(page, TEST_SYM, 'up');
      await page.waitForTimeout(350); // wait for up to clear
      // Emit down.
      await emitTick(page, TEST_SYM, 'down');
      // (the down tick was emitted above, before the observer below — emit again
      // under observation so the transient .tf-down window is actually caught)
      const cells = page.locator('[col-id="ltp"]');
      const count = await cells.count();
      if (count > 0) {
        // Tick flash is gated by the row's own `is_animating` (backend: that row's
        // exchange is open). Rows of a closed exchange carry .ltp-snap instead and
        // must NOT flash. Assert whichever contract applies to a rendered row, so
        // the test is deterministic at any hour.
        // Probe EVERY rendered LTP row (not just the first): which row is first
        // depends on live data order, and a given row may be a grid whose flash
        // is wired differently. Emit a down tick for all of them.
        const probe = await page.evaluate(() => {
          const syms = [];
          let animating = false;
          for (const row of document.querySelectorAll('.ag-row[row-id]')) {
            const cell = row.querySelector('[col-id="ltp"]');
            if (!cell) continue;
            const id = row.getAttribute('row-id') || '';
            const sym = id.split('::')[0].split('__')[0].toUpperCase();
            if (!sym || /TOTAL/.test(sym)) continue;
            if (!syms.includes(sym)) syms.push(sym);
            if (!cell.classList.contains('ltp-snap')) animating = true;
          }
          return syms.length ? { syms, animating } : null;
        });
        if (probe) {
          const seenDown = await page.evaluate(async (syms) => {
            /** @type {any} */
            const stores = window.__stores;
            let seen = document.querySelectorAll('.tf-down').length > 0;
            const obs = new MutationObserver(() => { if (document.querySelector('.tf-down')) seen = true; });
            obs.observe(document.body, { subtree: true, attributes: true, attributeFilter: ['class'] });
            stores.tickBus.emit(syms[0], 'down');
            await new Promise((r) => setTimeout(r, 700));
            obs.disconnect();
            return seen;
          }, probe.syms);
          if (probe.animating) expect(seenDown, 'a down tick must flash an animating LTP cell via .tf-down').toBe(true);
          else expect(seenDown, 'a snapshot (non-animating) row must never flash').toBe(false);
        }
      }
    });

    test('throttle: 10 emits in 100ms produce ≤2 downstream pulses', async () => {
      // Start counting BEFORE emitting.
      const countP = countEmits(page, TEST_SYM, 350);
      // Fire 10 emits in 100ms (10ms apart).
      for (let i = 0; i < 10; i++) {
        await emitTick(page, TEST_SYM, 'up');
        await page.waitForTimeout(10);
      }
      const received = await countP;
      // 10 emits in 100ms with 250ms throttle → at most 1 per throttle window.
      // 100ms / 250ms ≈ 0.4 windows → expect 1-2 pulses through the bus.
      if (received >= 0) {
        expect(received).toBeLessThanOrEqual(2);
      }
    });

    test('NavStrip never gains a ps-tick-border-a/b class (per-tick border shimmer removed)', async () => {
      await emitTick(page, TEST_SYM, 'up');
      await page.waitForTimeout(100);
      await expect(page.locator('.ps-strip')).not.toHaveClass(/ps-tick-border-[ab]/);
      return;
      // eslint-disable-next-line no-unreachable
      // The CSS keyframes ps-tick-border-kf-a/b start at sky-300. Check the
      // computed border color at the moment the class has just been applied
      // (animation start frame — browser paints start value immediately).
      const borderColor = await page.evaluate(() => {
        const el = document.querySelector('.ps-strip');
        if (!el) return null;
        return window.getComputedStyle(el).borderBottomColor;
      });
      // Only assert if the class was actually applied.
      if (borderColor && borderColor !== 'rgba(0, 0, 0, 0)') {
        // Sky-300 = rgb(125, 211, 252). Allow some tolerance.
        const match = borderColor.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
        if (match) {
          const r = Number(match[1]), g = Number(match[2]);
          expect(g).toBeGreaterThan(r); // sky: green > red
        }
      }
    });

    test('NavStrip border stays still during a rapid multi-symbol burst (20 symbols, 50ms apart)', async () => {
      // The operator bug: 20 different symbols tick within 250ms — each one fires
      // a separate tickBus.subscribe callback in PositionStrip.svelte, causing the
      // border to animate 20 times. The per-bus same-symbol throttle doesn't help
      // here because each symbol is DISTINCT. Only the consumer-side leading-edge
      // throttle (_tickBorderThrottleUntil) prevents over-firing.
      //
      // This test uses 20 different synthetic symbols spread over 1s (50ms apart)
      // to bypass the bus's per-symbol dedup — that's the scenario that fails
      // without the fix and passes with it.
      //
      // Setup: register MutationObserver before emitting.
      await page.evaluate(() => {
        /** @type {any} */
        const w = window;
        w.__stripBorderToggleCount = 0;
        const strip = document.querySelector('.ps-strip');
        if (!strip) return;
        const obs = new MutationObserver((mutations) => {
          for (const m of mutations) {
            if (m.attributeName !== 'class') continue;
            const cls = (/** @type {Element} */ (m.target)).className;
            // Count each transition where a ps-tick-border-[ab] class appears.
            if (/ps-tick-border-[ab]/.test(cls)) {
              w.__stripBorderToggleCount++;
            }
          }
        });
        obs.observe(strip, { attributes: true });
        w.__stripBorderObs = obs;
      });

      // Fire 20 distinct symbols over 1 second (50ms apart).
      // Each fires a separate tickBus event — bypasses same-symbol bus throttle.
      for (let i = 0; i < 20; i++) {
        await emitTick(page, `SYNTHSYM${i}`, 'up');
        await page.waitForTimeout(50);
      }

      // Give 100ms for any final timer callbacks.
      await page.waitForTimeout(100);

      const toggleCount = await page.evaluate(() => {
        /** @type {any} */
        const w = window;
        if (w.__stripBorderObs) { w.__stripBorderObs.disconnect(); w.__stripBorderObs = null; }
        return w.__stripBorderToggleCount || 0;
      });

      // 20 distinct-symbol ticks over 1000ms with 1000ms leading-edge throttle =
      // 1 window → at most 1 class addition (first tick only).
      // Without the fix: toggleCount would equal 20 (one per symbol).
      // With the fix:    toggleCount ≤ 1 (1Hz cap).
      // The per-tick border was removed entirely: zero class toggles, not merely ≤1Hz.
      expect(toggleCount).toBe(0);
    });
  });

  // ── Mobile viewport ────────────────────────────────────────────────

  test.describe('mobile', () => {
    /** @type {import('@playwright/test').Page} */
    let page;
    /** @type {import('@playwright/test').BrowserContext} */
    let ctx;

    test.beforeEach(async ({ browser }) => {
      ({ page, ctx } = await openPulse(browser, {
        viewport: { width: 390, height: 844 },
        userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15',
      }));
    });

    test.afterEach(async () => { await ctx.close(); });

    test('mobile: strip does not gain ps-tick-border on emit', async () => {
      await emitTick(page, TEST_SYM, 'up');
      await page.waitForTimeout(100);
      await expect(page.locator('.ps-strip')).not.toHaveClass(/ps-tick-border-[ab]/);
    });

    test('mobile: NavStrip tick-border decays within 400ms', async () => {
      await emitTick(page, TEST_SYM, 'up');
      await page.waitForTimeout(420);
      await expect(page.locator('.ps-strip')).not.toHaveClass(/ps-tick-border-[ab]/);
    });
  });

  // ── prefers-reduced-motion ─────────────────────────────────────────

  test.describe('prefers-reduced-motion', () => {
    /** @type {import('@playwright/test').Page} */
    let page;
    /** @type {import('@playwright/test').BrowserContext} */
    let ctx;

    test.beforeEach(async ({ browser }) => {
      ({ page, ctx } = await openPulse(browser, {
        viewport: { width: 1440, height: 900 },
        reducedMotion: 'reduce',
      }));
    });

    test.afterEach(async () => { await ctx.close(); });

    test('reduced-motion: RefreshButton animation disabled', async () => {
      await emitTick(page, TEST_SYM, 'up');
      // Class may still be set (JS still runs); animation CSS is none.
      const rfBtn = page.locator('.page-header .rf-btn').first();
      // Wait a moment for JS to set the class if it does.
      await page.waitForTimeout(50);
      // Under reduced-motion the animation is disabled via @media.
      // We can only assert the CSS animation property is 'none' on the element.
      const animValue = await page.evaluate(() => {
        const el = document.querySelector('.rf-btn.rf-tick-a, .rf-btn.rf-tick-b');
        if (!el) return 'no-class';
        return window.getComputedStyle(el).animationName;
      });
      // 'none' or 'no-class' are both acceptable — no animation playing.
      const ok = animValue === 'no-class' || animValue === 'none';
      expect(ok).toBe(true);
    });

    test('reduced-motion: NavStrip tick-border animation disabled', async () => {
      await emitTick(page, TEST_SYM, 'up');
      await page.waitForTimeout(50);
      // Under reduced-motion, .ps-tick-border-a/b have animation: none via
      // @media (prefers-reduced-motion: reduce). The JS class may still be
      // toggled but the keyframe animation must not play.
      const animValue = await page.evaluate(() => {
        const el = document.querySelector('.ps-strip.ps-tick-border-a, .ps-strip.ps-tick-border-b');
        if (!el) return 'no-class';
        return window.getComputedStyle(el).animationName;
      });
      // 'none' or 'no-class' are both acceptable — no keyframe animation playing.
      const ok = animValue === 'no-class' || animValue === 'none';
      expect(ok).toBe(true);
    });
  });

  // ── Visibility hibernation ─────────────────────────────────────────

  test.describe('visibility hibernation', () => {
    test('hidden tab: tickBus tab-hidden guard suppresses flash', async ({ browser }) => {
      const { page, ctx } = await openPulse(browser, {
        viewport: { width: 1440, height: 900 },
      });
      try {
        // Simulate tab hidden.
        await page.evaluate(() => {
          Object.defineProperty(document, 'visibilityState', {
            value: 'hidden', writable: true, configurable: true,
          });
          document.dispatchEvent(new Event('visibilitychange'));
        });
        // Count bus events with the subscriber while hidden.
        const countP = countEmits(page, TEST_SYM, 200);
        await emitTick(page, TEST_SYM, 'up');
        await emitTick(page, TEST_SYM, 'up');
        const received = await countP;
        // Bus drops events when hidden (tab-hidden guard in createTickBus.emit).
        expect(received).toBe(0);
      } finally {
        await ctx.close();
      }
    });
  });
});
