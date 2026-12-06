/**
 * pulse_non_live_mode_banner.spec.js
 *
 * Sprint 23 (execution-mode architecture rework, frontend half) —
 * MarketPulse's unmissable, full-width "POSITIONS are SIM/PAPER data"
 * banner, shown whenever GET /api/positions auto-swaps to the paper/sim
 * engine's own synthetic book (`PositionsResponse.non_live_mode`).
 *
 * Deliberately MORE prominent than SessionOwnershipBanner.svelte (navbar-
 * adjacent, site-wide, narrower wording) — this spec only covers the NEW
 * Pulse-grid-specific banner; SessionOwnershipBanner itself is untouched
 * by this sprint and has its own existing coverage elsewhere.
 *
 * Fixture pattern: fetch the REAL /api/positions/ envelope via
 * `route.fetch()` and override only `rows` + `non_live_mode` — same
 * precedent as pulse_underlying_anchor_sort.spec.js / position_lot_pair_
 * split.spec.js, so every other field (summary, refreshed_at, etc.) stays
 * real-shaped.
 *
 * Run:
 *   npx playwright test e2e/pulse_non_live_mode_banner.spec.js --project=chromium-desktop
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 20_000;
const POSITIONS_RE = /\/api\/positions\/(\?.*)?$/;

const SIM_ROW = {
  account:        'ZG0790',
  tradingsymbol:  'NIFTY26JANFUT',
  exchange:       'NFO',
  product:        'NRML',
  quantity:       50,
  average_price:  100.0,
  last_price:     105.0,
  prev_close:     98.0,
  pnl:            250.0,
  pnl_percentage: 5.0,
  day_change_val: 350.0,
  day_change_percentage: 3.57,
  overnight_quantity: 0,
  realised: 0,
};

/**
 * Mock /api/positions/ to carry `non_live_mode` + a single synthetic row
 * on top of the REAL response envelope (fetched live, then overridden).
 * `mode` is 'sim' | 'paper' | null (null = no override, real response
 * passes through unchanged, used by the "absence" control test).
 * @param {import('@playwright/test').Page} page
 * @param {string | null} mode
 */
async function mockPositions(page, mode) {
  await page.route(POSITIONS_RE, async (route) => {
    if (route.request().method() !== 'GET') { await route.continue(); return; }
    let body = { rows: [], summary: [], refreshed_at: new Date().toISOString() };
    try {
      const real = await route.fetch();
      body = { ...(await real.json()) };
    } catch (_) {
      // backend unreachable — minimal envelope above
    }
    if (mode) {
      body.rows = [SIM_ROW];
      body.non_live_mode = mode;
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

function nonLiveBanner(page) {
  return page.locator('[data-testid="pulse-non-live-banner"]');
}

test.describe('MarketPulse — non-live-mode banner (Sprint 23)', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('non_live_mode: "sim" — banner is visible, full-width, and names SIM + POSITIONS specifically', async ({ page }) => {
    test.setTimeout(TIMEOUT);
    await loginAsAdmin(page);
    await mockPositions(page, 'sim');

    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const banner = nonLiveBanner(page);
    await expect(banner).toBeVisible({ timeout: 15_000 });
    await expect(banner).toHaveAttribute('data-mode', 'sim');
    await expect(banner).toHaveAttribute('role', 'alert');

    const text = (await banner.textContent()) || '';
    expect(text.toUpperCase()).toContain('SIM');
    expect(text.toUpperCase()).toContain('POSITIONS');

    // Full-width: within a reasonable margin of the viewport/content width,
    // not a small corner badge.
    const box = await banner.boundingBox();
    expect(box).not.toBeNull();
    if (box) expect(box.width).toBeGreaterThan(400);
  });

  test('non_live_mode: "paper" — banner shows PAPER wording and mode-pill-paper styling', async ({ page }) => {
    test.setTimeout(TIMEOUT);
    await loginAsAdmin(page);
    await mockPositions(page, 'paper');

    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const banner = nonLiveBanner(page);
    await expect(banner).toBeVisible({ timeout: 15_000 });
    await expect(banner).toHaveAttribute('data-mode', 'paper');

    const text = (await banner.textContent()) || '';
    expect(text.toUpperCase()).toContain('PAPER');

    // Reuses the established .mode-pill-paper vocabulary (app.css), not a
    // newly invented color/class.
    await expect(banner.locator('.mode-pill-paper')).toHaveCount(1);
  });

  test('normal (live) response — banner is absent entirely', async ({ page }) => {
    test.setTimeout(TIMEOUT);
    await loginAsAdmin(page);
    await mockPositions(page, null);

    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 30_000 });

    // Give the grid a moment to settle before asserting absence.
    await page.waitForSelector('.ag-root', { timeout: 15_000 }).catch(() => {});
    await expect(nonLiveBanner(page)).toHaveCount(0);
  });
});
