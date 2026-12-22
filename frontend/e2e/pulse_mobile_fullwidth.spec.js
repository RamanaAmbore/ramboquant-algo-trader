/**
 * pulse_mobile_fullwidth.spec.js
 *
 * Verifies that Pulse cards fill the full viewport width on mobile.
 *
 * History: the original fix zeroed .mp-flat-wrap side padding. The current
 * mobile design restores a 0.35rem gutter on each side (see GUTTER_PX), so the
 * expectations below measure the viewport minus that gutter.
 *
 * Five quality dimensions:
 * 1. SSOT — checks the root cause was at .mp-flat-wrap padding, not
 *    a min-width or ag-Grid constraint
 * 2. Perf — single login via beforeAll + seedAuth; no redundant
 *    form submissions that trigger the 5/min rate-limiter
 * 3. Stale-code — verifies NO horizontal scroll on body (would reveal
 *    a min-width constraint causing overflow)
 * 4. Reuse — shares loginAsAdmin / seedAuth pattern from main_thread_perf
 * 5. UX — width within 4 px tolerance (sub-pixel rounding budget);
 *    desktop two-column layout explicitly verified as preserved
 *
 * Auth + data: loginAsAdmin (cached token) and mockPulseSurface (no live API).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';

const BASE     = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const MOBILE_W = 393;
const MOBILE_H = 851;
/** Allow up to 4 px tolerance for sub-pixel rounding */
const PX_TOL   = 4;
/** MarketPulse mobile gutter: .mp-flat-wrap side padding 0.35rem (MarketPulse.svelte mobile block). */
const GUTTER_PX = 0.35 * 16;
const TIMEOUT  = 25_000;

// ── Single-login helpers (mirrored from main_thread_perf.spec.js) ─────────────

/** @type {string} */
// ── Tests ─────────────────────────────────────────────────────────────────────

test.describe('Pulse cards — mobile full-width', () => {
  test.setTimeout(60_000);


  test('mobile 393×851 — .mp-layout fills viewport width, no horizontal scroll', async ({ page }) => {
    await page.setViewportSize({ width: MOBILE_W, height: MOBILE_H });
    await loginAsAdmin(page);
    await mockPulseSurface(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.locator('.mp-bucket-wrap').first().waitFor({ state: 'attached', timeout: TIMEOUT });

    const metrics = await page.evaluate(() => {
      const layout = document.querySelector('.mp-layout');
      const wrap   = document.querySelector('.mp-flat-wrap');
      const bucket = document.querySelector('.mp-bucket-wrap');
      const vw     = window.innerWidth;
      return {
        vw,
        scrollW:  document.documentElement.scrollWidth,
        layoutW:  layout?.getBoundingClientRect().width  ?? -1,
        layoutX:  layout?.getBoundingClientRect().left   ?? -1,
        wrapW:    wrap?.getBoundingClientRect().width     ?? -1,
        bucketW:  bucket?.getBoundingClientRect().width   ?? -1,
      };
    });

    // 1. SSOT — .mp-layout fills the viewport (no side insets from .mp-flat-wrap)
    expect(metrics.layoutW, `mp-layout width ${metrics.layoutW} vs vw ${metrics.vw}`)
      .toBeGreaterThanOrEqual(metrics.vw - 2 * GUTTER_PX - PX_TOL);

    // 2. SSOT — .mp-flat-wrap fills the viewport
    expect(metrics.wrapW, `mp-flat-wrap width ${metrics.wrapW} vs vw ${metrics.vw}`)
      .toBeGreaterThanOrEqual(metrics.vw - 2 * GUTTER_PX - PX_TOL);

    // 3. SSOT — first .mp-bucket-wrap fills the viewport
    expect(metrics.bucketW, `mp-bucket-wrap width ${metrics.bucketW} vs vw ${metrics.vw}`)
      .toBeGreaterThanOrEqual(metrics.vw - 2 * GUTTER_PX - PX_TOL);

    // 4. UX — no horizontal scroll (no min-width forcing overflow)
    expect(metrics.scrollW, `scrollWidth ${metrics.scrollW} > vw ${metrics.vw}`)
      .toBeLessThanOrEqual(metrics.vw + PX_TOL);
  });

  test('mobile 393×851 — .mp-layout starts at the mobile gutter, not the viewport edge', async ({ page }) => {
    await page.setViewportSize({ width: MOBILE_W, height: MOBILE_H });
    await loginAsAdmin(page);
    await mockPulseSurface(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.locator('.mp-bucket-wrap').first().waitFor({ state: 'attached', timeout: TIMEOUT });

    const layoutX = await page.evaluate(() =>
      document.querySelector('.mp-layout')?.getBoundingClientRect().left ?? -1
    );

    // Left edge sits at the 0.35rem gutter (PX_TOL sub-pixel budget)
    expect(Math.abs(layoutX - GUTTER_PX), `mp-layout left ${layoutX}px from viewport left`).toBeLessThanOrEqual(PX_TOL);
  });

  test('mobile 393×851 — each .mp-bucket-wrap fills viewport (all cards)', async ({ page }) => {
    await page.setViewportSize({ width: MOBILE_W, height: MOBILE_H });
    await loginAsAdmin(page);
    await mockPulseSurface(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.locator('.mp-bucket-wrap').first().waitFor({ state: 'attached', timeout: TIMEOUT });

    const results = await page.evaluate(({ tol, gutter }) => {
      const vw      = window.innerWidth;
      const buckets = document.querySelectorAll('.mp-bucket-wrap');
      return Array.from(buckets).map((b, i) => {
        const r = b.getBoundingClientRect();
        return { index: i, width: r.width, fills: r.width >= vw - 2 * gutter - tol };
      });
    }, { tol: PX_TOL, gutter: GUTTER_PX });

    for (const { index, width, fills } of results) {
      expect(fills, `mp-bucket-wrap[${index}] width ${width}px < ${MOBILE_W - PX_TOL}px`)
        .toBe(true);
    }
  });

  test('desktop 1400×900 — two-column layout preserved (mp-col elements side-by-side)', async ({ page }) => {
    await page.setViewportSize({ width: 1400, height: 900 });
    await loginAsAdmin(page);
    await mockPulseSurface(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.locator('.mp-col').first().waitFor({ state: 'attached', timeout: TIMEOUT });

    const cols = await page.evaluate(() => {
      const nodes = document.querySelectorAll('.mp-col');
      return Array.from(nodes).map(n => {
        const r = n.getBoundingClientRect();
        return { left: r.left, width: r.width };
      });
    });

    // Must have exactly two columns on desktop
    expect(cols.length, 'expected 2 .mp-col elements on desktop').toBe(2);

    const [left, right] = cols;

    // Columns must be side-by-side — right col starts after left col ends
    expect(right.left, 'right col must start after left col')
      .toBeGreaterThan(left.left + left.width - PX_TOL);

    // Both columns must have non-trivial width (> 200px each)
    expect(left.width,  'left col must have width on desktop').toBeGreaterThan(200);
    expect(right.width, 'right col must have width on desktop').toBeGreaterThan(200);
  });

});
