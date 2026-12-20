/**
 * wave2_holdings_daypnl_cross_surface_ssot.spec.js
 *
 * Cross-surface regression guard for 2026-12 Wave 2 Fix 2 — the key
 * cross-surface check for the whole wave.
 *
 * Scenario: a single holding row where `average_price === prev_close`
 * (a purely coincidental equality) AND the broker's own `day_change_val`
 * is a deliberately WRONG sentinel (450). Before Fix 2, pulseUnified.js's
 * own holdings-merge had an extra "Guard 2" that special-cased
 * `holdClose === holdAvg` and fell back to the (wrong, here) sentinel —
 * a formula portfolioStore.svelte.js's `_holdTier2` (the real NavStrip
 * H:1 SSOT) never had. So MarketPulse's Holdings Summary grid could show
 * a DIFFERENT number (450) than NavStrip's H pill (which correctly
 * computed (2700-2500)*100 = 20000) for the exact same book.
 *
 * Fix 2 makes BOTH surfaces call the one shared `holdingDayPnl()`
 * (nav.js). This spec proves four independent render paths — NavStrip's
 * H pill, MarketPulse's Holdings Summary TOTAL row, NavBreakdown's H-slot
 * popup TOTAL row, and PerformancePage's Holdings-All grid TOTAL row —
 * all now show the IDENTICAL value (20000), none showing the wrong
 * sentinel (450) that the pre-fix divergence would have leaked through
 * at least one of these paths.
 *
 * Why these four specifically: all four read `holdingsDayPnlStore`
 * (a thin shim over `portfolioStore.holdings`) for their TOTAL figure —
 * NavStrip directly, MarketPulse's Holdings Summary `day_pnl` column
 * directly, NavBreakdown's `_hByAcct`/`_hTotal.todayMtm` directly, and
 * PerformancePage's `makeHoldingsTotals`'s `total_day_change` directly.
 * (PerformancePage's own PER-ROW holdings cell is a separate, raw
 * backend-passthrough value — out of scope for this consolidation; only
 * its TOTAL row is covered here.)
 *
 * Five quality dimensions:
 *  1. SSOT   — this IS the cross-surface SSOT guard for Fix 2
 *  2. Perf   — single mocked fetch per surface, no live polling wait
 *  3. Stale  — proves the OLD wrong sentinel (450) never leaks through
 *  4. Reuse  — exercises the real holdingsDayPnlStore shim + portfolioStore
 *  5. UX     — NavStrip pill, MarketPulse grid, NavBreakdown popup and
 *              PerformancePage grid all agree on the SAME visible number
 *
 * Run:
 *   cd frontend && npx playwright test wave2_holdings_daypnl_cross_surface_ssot --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const ACCOUNT = 'ZG0790';

// average_price === prev_close (coincidental) — the exact condition the
// REMOVED pulseUnified "Guard 2" used to special-case. day_change_val is
// a deliberately WRONG sentinel the canonical formula must ignore.
const HOLDING_ROW = {
  account: ACCOUNT,
  tradingsymbol: 'TCS',
  symbol: 'TCS',
  exchange: 'NSE',
  quantity: 100,
  average_price: 2500,
  prev_close: 2500,
  last_price: 2700,
  close_price: 2500,
  pnl: 20000,
  day_change_val: 450,
  day_change_percentage: 0.018,
  cur_val: 270000,
  inv_val: 250000,
};

const SUMMARY_ROW = {
  account: ACCOUNT,
  pnl: 20000,
  day_change_val: 450,
  day_change_percentage: 0.018,
  cur_val: 270000,
  inv_val: 250000,
};
const SUMMARY_TOTAL = { ...SUMMARY_ROW, account: 'TOTAL' };

// (2700 - 2500) * 100 — the canonical holdingDayPnl() result, ignoring
// both the wrong day_change_val sentinel AND the coincidental
// average_price===prev_close equality.
const EXPECTED_DAY_PNL = 20000;
const WRONG_SENTINEL = 450;

const EMPTY_BOOK = {
  rows: [],
  summary: [],
  refreshed_at: 'healthy-poll',
  as_of: null,
  stale_accounts: [],
};

/** @param {import('@playwright/test').Page} page */
async function installMocks(page) {
  await page.route('**/api/positions/**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(EMPTY_BOOK) })
  );
  await page.route('**/api/holdings/**', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        rows: [HOLDING_ROW],
        summary: [SUMMARY_ROW, SUMMARY_TOTAL],
        refreshed_at: 'healthy-poll',
        as_of: null,
        stale_accounts: [],
      }),
    })
  );
  await page.route('**/api/funds/**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(EMPTY_BOOK) })
  );
}

/** Strip a ₹ prefix / thousands separators and parse a compact (K/L/C) aggregate string back to a number. */
function parseAgg(text) {
  const t = String(text ?? '').replace(/[₹,\s]/g, '');
  const m = t.match(/^(-?\d+(?:\.\d+)?)(K|L|C)?$/i);
  if (!m) return NaN;
  const n = Number(m[1]);
  const suffix = (m[2] || '').toUpperCase();
  if (suffix === 'K') return n * 1_000;
  if (suffix === 'L') return n * 100_000;
  if (suffix === 'C') return n * 10_000_000;
  return n;
}

test.describe('Wave 2 Fix 2 — holdings Day P&L cross-surface SSOT', () => {
  test.setTimeout(90_000);

  test('NavStrip H pill, MarketPulse Holdings Summary TOTAL, NavBreakdown H-slot TOTAL, and PerformancePage Holdings TOTAL all show the identical, correct value', async ({ page }) => {
    await loginAsAdmin(page);
    await installMocks(page);

    // ── 1. NavStrip H pill (today MTM — slot index 0 of the H .ps-agg) ──
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: 20_000 });

    const hPill = strip.locator('.ps-agg').nth(2);
    const hTodayMtm = hPill.locator('.ps-agg-v').nth(0);
    await expect(hTodayMtm).toBeVisible({ timeout: 20_000 });
    const navStripText = (await hTodayMtm.innerText()).trim();
    const navStripValue = parseAgg(navStripText);
    expect(navStripValue, `NavStrip H pill must show ${EXPECTED_DAY_PNL}, not the wrong sentinel or NaN — got "${navStripText}"`)
      .toBeCloseTo(EXPECTED_DAY_PNL, 0);
    expect(navStripValue).not.toBeCloseTo(WRONG_SENTINEL, 0);

    // ── 1b. MarketPulse MAIN Holdings grid — the per-ROW cell this is really
    //        about. The Summary grid (step 2 below) and NavStrip/NavBreakdown
    //        (steps 1/3) all already read the SAME `holdingsDayPnlStore`
    //        shim even before Fix 2 — pulseUnified.js's own
    //        `mergeHoldingRows()` (the function Fix 2 actually changed)
    //        only feeds THIS main, per-symbol grid's `day_pnl` cell. This
    //        is the one check that would have failed on the pre-fix code
    //        (showing the wrong sentinel 450 via the removed Guard 2).
    await page.waitForSelector('.mp-bucket-holdings .bucket-grid .ag-row', { timeout: 20_000 });
    const mainRowCell = page.locator('.mp-bucket-holdings .bucket-grid .ag-row .ag-cell[col-id="day_pnl"]').first();
    await expect(mainRowCell).toBeVisible({ timeout: 20_000 });
    const mainRowText = (await mainRowCell.innerText()).trim();
    const mainRowValue = parseAgg(mainRowText);
    expect(mainRowValue, `MarketPulse MAIN Holdings grid row must show ${EXPECTED_DAY_PNL} (via the fixed holdingDayPnl()) — got "${mainRowText}"`)
      .toBeCloseTo(EXPECTED_DAY_PNL, 0);
    expect(mainRowValue, 'must not show the wrong sentinel the removed Guard 2 used to fall back to')
      .not.toBeCloseTo(WRONG_SENTINEL, 0);

    // ── 2. MarketPulse Holdings Summary TOTAL row ("day_pnl" column) ────
    const holdSummarySection = page.locator('.mp-holdings-summary, .holdings-summary').first();
    await holdSummarySection.waitFor({ state: 'attached', timeout: 20_000 }).catch(() => {});
    const holdTotalCell = page.locator('.ag-floating-bottom [col-id="day_pnl"]').first();
    await expect(holdTotalCell).toBeVisible({ timeout: 20_000 });
    const mpText = (await holdTotalCell.innerText()).trim();
    const mpValue = parseAgg(mpText);
    expect(mpValue, `MarketPulse Holdings Summary TOTAL must show ${EXPECTED_DAY_PNL} — got "${mpText}"`)
      .toBeCloseTo(EXPECTED_DAY_PNL, 0);
    expect(mpValue).not.toBeCloseTo(WRONG_SENTINEL, 0);

    // ── 3. NavBreakdown H-slot popup TOTAL row ("todayMtm" column) ──────
    await hTodayMtm.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible({ timeout: 10_000 });
    const navBdCell = panel.locator('.nav-bd-ag .ag-floating-bottom [col-id="todayMtm"]').first();
    await expect(navBdCell).toBeVisible({ timeout: 15_000 });
    const navBdText = (await navBdCell.innerText()).trim();
    const navBdValue = parseAgg(navBdText);
    expect(navBdValue, `NavBreakdown H-slot TOTAL must show ${EXPECTED_DAY_PNL} — got "${navBdText}"`)
      .toBeCloseTo(EXPECTED_DAY_PNL, 0);
    expect(navBdValue).not.toBeCloseTo(WRONG_SENTINEL, 0);

    // ── 4. PerformancePage Holdings-All grid TOTAL row ("day_change_val" column) ──
    // PerformancePage.svelte deliberately also feeds `pulseHoldingsStore`
    // on load (2026-12-01, "`/performance` is a public page outside the
    // algo layout, so nothing else here would ever otherwise feed this
    // store") specifically so `holdingsDayPnlStore.total` (and this
    // page's own `makeHoldingsTotals`'s `total_day_change` fallback-to-
    // store read) resolves here too, on a cold/isolated page load, not
    // only when `/pulse` has already warmed it in the same session.
    // `hTotals` is computed once per `loadData()` call (not a reactive
    // $derived), so the FIRST paint can transiently show a fallback
    // value before that ingest + recompute settles — poll for the real
    // value rather than a one-shot read.
    // `?tab=holdings` — the Holdings "Breakdown" section is hidden
    // (`class:hidden`) under the default `positions` tab, and `activeTab`
    // reads straight from this query param.
    await page.goto('/performance?tab=holdings', { waitUntil: 'domcontentloaded' });
    // Scoped to the "Breakdown" (per-row, not Summary) grid specifically —
    // both holdingsAllCols and holdingsSummaryCols declare a
    // `day_change_val` field, so an unscoped selector can resolve to
    // either (including one that's hidden behind a collapsed/inactive view).
    const perfTotalCell = page
      .locator('[data-testid="holdings-breakdown-grid"] .ag-floating-bottom [col-id="day_change_val"]')
      .first();
    await expect(perfTotalCell).toBeVisible({ timeout: 20_000 });
    await expect
      .poll(async () => parseAgg((await perfTotalCell.innerText()).trim()), { timeout: 20_000 })
      .toBeCloseTo(EXPECTED_DAY_PNL, 0);
    const perfText = (await perfTotalCell.innerText()).trim();
    const perfValue = parseAgg(perfText);
    expect(perfValue, `PerformancePage Holdings TOTAL must show ${EXPECTED_DAY_PNL} — got "${perfText}"`)
      .toBeCloseTo(EXPECTED_DAY_PNL, 0);
    expect(perfValue).not.toBeCloseTo(WRONG_SENTINEL, 0);

    // ── Final cross-surface identity check ──────────────────────────────
    expect([navStripValue, mpValue, navBdValue, perfValue].every((v) => Math.abs(v - EXPECTED_DAY_PNL) < 1))
      .toBe(true);
  });
});
