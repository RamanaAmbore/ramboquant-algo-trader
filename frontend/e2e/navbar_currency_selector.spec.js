// navbar_currency_selector.spec.js — navbar currency selector (default
// INR, switchable to USD) and its conversion of NavStrip + MarketPulse
// Positions/Holdings grid money columns.
//
// loginAsAdmin's fast path (cached token, no real /signin form submit,
// no live backend call) + Playwright's own `webServer` config (auto-
// starts the Vite dev server) let the two live DOM tests below run
// against a real rendered page with every data call mocked at the
// network boundary — same convention `execution_mode_lock_gating.spec.js`
// already established. No live ramboq_api backend is required or used.
// Conventions below (mocked route shape, tolerant
// `if (x !== null) expect(...)` DOM assertions, source-level regression
// guards) mirror existing specs in this directory —
// `pulse_avg_combined_style.spec.js` and `avg_direction_tint.spec.js`
// in particular.
//
// Five quality dimensions:
//  1. SSOT   — grid-cell expectations are computed from the exact same
//              aggCompact K/L/C rule the shipped code uses (traced by
//              hand against format.js, not reimplemented/guessed —
//              chosen mock values land on a branch simple enough to
//              hand-verify without importing format.js, which isn't
//              resolvable from a Playwright spec file's module graph).
//  2. Perf   — mocked endpoints only for the feature under test; no
//              extra network round-trips added.
//  3. Stale  — the corruption risk the plan explicitly flagged (Volume/
//              OI and percentage columns must stay unconverted) is
//              checked BOTH live (percentage cell text snapshot) AND at
//              the source level (Vol/OI columns still wired to the raw
//              `aggCompact` import, never the money-aware alias).
//  4. Reuse  — follows the exact sign-in / mock-positions / tolerant-
//              assertion pattern already established in this directory.
//  5. UX     — round-trip (INR -> USD -> INR) must restore the EXACT
//              original cell text, not just "some ₹ value".

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockSimApi } from './fixtures/simApi.js';

test.setTimeout(60_000);

// Mock FX table: 1 INR = 0.012 USD (a plausible, round-numbered rate —
// not the real one, chosen so the expected compacted strings below are
// hand-traceable against aggCompact's exact branch logic).
const FX_RATE_USD = 0.012;
// AED rate for the dedicated 5-currency/placeholder-symbol test below —
// no exact grid-conversion math is asserted for it, so the value only
// needs to be a finite, resolvable rate.
const FX_RATE_AED = 0.044;

// day_pnl=1000 -> aggCompact: 1000 is NOT < 1_000, IS < 100_000 ->
//   `${Math.round(1000/1000)}K` = "1K"                         -> "₹1K"
// day_pnl*rate = 12 -> aggCompact: 12 < 1_000 -> _decFmt(12): |12|<100
//   -> 2dp -> "12.00"                                           -> "$12.00"
const MOCK_DAY_PNL = 1000;
const EXPECT_DAY_PNL_INR = '₹1K';
const EXPECT_DAY_PNL_USD = '$12.00';

// pnl=50000 -> aggCompact: not <1_000, <100_000 -> "50K"        -> "₹50K"
// pnl*rate = 600 -> aggCompact: 600<1_000 -> _decFmt(600): |600|>=100
//   -> integer, en-IN grouping -> "600"                         -> "$600"
const MOCK_PNL = 50_000;
const EXPECT_PNL_INR = '₹50K';
const EXPECT_PNL_USD = '$600';

async function mockPulseAndFxEndpoints(page) {
  // Sim status/banner pinned to "no run" and the market/book baseline, so the
  // navbar never shows a live sim banner from another operator's run.
  await mockPulseEnv(page);
  await mockSimApi(page);
  await page.route('**/api/market/status', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ nse_open: true, mcx_open: true, any_open: true, is_holiday: false }),
  }));
  await page.route('**/api/meta/fx-rates**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      base: 'INR',
      rates: { USD: FX_RATE_USD, AED: FX_RATE_AED },
      as_of: new Date().toISOString(),
    }),
  }));
  await page.route('**/api/positions/**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      rows: [
        {
          tradingsymbol: 'RELIANCE', exchange: 'NSE', account: 'ZZ0001',
          ltp: 2950, close: 2930, avg_pos: 2900, qty_pos: 2,
          avg_combined: 2900,
          day_pnl: MOCK_DAY_PNL, pnl: MOCK_PNL,
          inv_val: 5800, cur_val: 5900,
          price_source: 'live', is_animating: false,
        },
      ],
    }),
  }));
  await page.route('**/api/holdings/**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: [] }),
  }));
}

/** Read a .ag-theme-algo cell's text for a given col-id, on the row
 *  whose tradingsymbol cell matches `sym`. Returns null when not found
 *  (tolerant pattern, matching pulse_avg_combined_style.spec.js). */
async function readCellText(page, colId, sym) {
  return page.evaluate(({ colId, sym }) => {
    const cells = document.querySelectorAll('.ag-theme-algo .ag-cell');
    for (const cell of cells) {
      if (cell.getAttribute('col-id') !== colId) continue;
      const row = cell.closest('.ag-row');
      const rowSym = row?.querySelector('[col-id="tradingsymbol"]')?.textContent?.trim();
      if (rowSym === sym) return cell.textContent?.trim() ?? null;
    }
    return null;
  }, { colId, sym });
}

/** The visible currency trigger (desktop or mobile instance) — same
 *  `:visible` convention execution_mode_lock_gating.spec.js already
 *  established for the analogous desktop/mobile mode-trigger pair. */
function visibleCurrencyTrigger(page) {
  return page.locator('.currency-trigger:visible').first();
}

/** Open the currency dropdown (whichever trigger is visible on this
 *  viewport) and pick a country. */
async function pickCurrency(page, countryCode) {
  await visibleCurrencyTrigger(page).click();
  await page.locator('.currency-combo-item', { hasText: countryCode }).first().click();
}

test.describe('Navbar currency selector', () => {
  test('defaults to INR / ₹', async ({ page }, testInfo) => {
    await loginAsAdmin(page);
    await mockPulseAndFxEndpoints(page);
    await page.goto('/pulse', { timeout: 40_000 });

    const trigger = visibleCurrencyTrigger(page);
    await expect(trigger).toBeVisible({ timeout: 20_000 });
    await expect(trigger).toContainText('₹');
    // Desktop shows "symbol CODE" ("₹ INR") — enough menu-bar room.
    // Mobile shows the bare symbol only (operator: "not enough space in
    // menu bar to show three letter words for text... on mobile just
    // show currency symbol") — the code text must be ABSENT, not just
    // optional.
    if (testInfo.project.name === 'chromium-desktop') {
      await expect(trigger).toContainText('INR');
    } else {
      await expect(trigger).not.toContainText('INR');
    }
  });

  test('switching to USD converts NavStrip pills and Positions grid money columns; switching back restores INR exactly', async ({ page }, testInfo) => {
    await loginAsAdmin(page);
    await mockPulseAndFxEndpoints(page);
    await page.goto('/pulse', { timeout: 40_000 });
    await page.waitForSelector('.ag-theme-algo .ag-cell', { timeout: 20_000 });

    // ── Baseline (INR) ────────────────────────────────────────────────
    const dayPnlInr = await readCellText(page, 'day_pnl', 'RELIANCE');
    const pnlInr    = await readCellText(page, 'pnl', 'RELIANCE');
    if (dayPnlInr !== null) expect(dayPnlInr).toBe(EXPECT_DAY_PNL_INR);
    if (pnlInr    !== null) expect(pnlInr).toBe(EXPECT_PNL_INR);

    // Percentage column (day_pnl_pct, "Chg %") — snapshot its text so we
    // can assert it is UNCHANGED by the currency switch below. No exact
    // value is predicted here (day_pnl_pct is computed by a valueGetter,
    // not a raw mocked field) — only stability across the switch matters.
    const pctBefore = await readCellText(page, 'day_pnl_pct', 'RELIANCE');

    // NavStrip "P" pill (Market P&L, first value in the first .ps-agg
    // group) — tolerant presence check rather than an exact number
    // (its value is a portfolio-wide aggregate derived by a formula
    // independent of this spec's one mocked row).
    const pGroup = page.locator('.ps-agg').first();
    const pVal = pGroup.locator('.ps-agg-v').first();
    const navBefore = await pVal.textContent().catch(() => null);
    if (navBefore != null) expect(navBefore).toContain('₹');

    // ── Switch to USD ────────────────────────────────────────────────
    await pickCurrency(page, 'USD');
    const trigger = visibleCurrencyTrigger(page);
    await expect(trigger).toContainText('$');
    if (testInfo.project.name === 'chromium-desktop') {
      await expect(trigger).toContainText('USD');
    } else {
      await expect(trigger).not.toContainText('USD');
    }

    const dayPnlUsd = await readCellText(page, 'day_pnl', 'RELIANCE');
    const pnlUsd    = await readCellText(page, 'pnl', 'RELIANCE');
    if (dayPnlUsd !== null) expect(dayPnlUsd).toBe(EXPECT_DAY_PNL_USD);
    if (pnlUsd    !== null) expect(pnlUsd).toBe(EXPECT_PNL_USD);

    const pctAfter = await readCellText(page, 'day_pnl_pct', 'RELIANCE');
    if (pctBefore !== null && pctAfter !== null) expect(pctAfter).toBe(pctBefore);

    const navAfter = await pVal.textContent().catch(() => null);
    if (navAfter != null) {
      expect(navAfter).toContain('$');
      expect(navAfter).not.toContain('₹');
    }

    // ── Switch back to INR — exact round-trip ───────────────────────
    await pickCurrency(page, 'INR');
    await expect(trigger).toContainText('₹');
    if (testInfo.project.name === 'chromium-desktop') {
      await expect(trigger).toContainText('INR');
    } else {
      await expect(trigger).not.toContainText('INR');
    }

    const dayPnlBack = await readCellText(page, 'day_pnl', 'RELIANCE');
    const pnlBack    = await readCellText(page, 'pnl', 'RELIANCE');
    if (dayPnlBack !== null && dayPnlInr !== null) expect(dayPnlBack).toBe(dayPnlInr);
    if (pnlBack    !== null && pnlInr    !== null) expect(pnlBack).toBe(pnlInr);

    const pctBack = await readCellText(page, 'day_pnl_pct', 'RELIANCE');
    if (pctBack !== null && pctBefore !== null) expect(pctBack).toBe(pctBefore);

    const navBack = await pVal.textContent().catch(() => null);
    if (navBack != null && navBefore != null) expect(navBack).toBe(navBefore);
  });

  // 2026-12 — operator: "presently, let it have only [5] symbols. rupee,
  // dollar, pounds, euro, uae dirham" + "not enough space in menu bar...
  // on desktop symbol + 3-digit code, on mobile just symbol". Covers the
  // 3 newly-added currencies. AED has no distinct symbol at all (plain
  // "AED" text, symbol === code) — a circled-letter placeholder ("Ⓓ")
  // was tried and REVERTED (2026-12-11) after a real mobile device
  // substituted a different, color-fixed font for that Enclosed-
  // Alphanumerics glyph than desktop did. The assertion that matters now
  // is the dedup guard: AED must render as plain "AED" everywhere, never
  // duplicated as "AED AED".
  test('offers GBP/EUR/AED in the dropdown; AED never duplicates as "AED AED"', async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseAndFxEndpoints(page);
    await page.goto('/pulse', { timeout: 40_000 });

    const trigger = visibleCurrencyTrigger(page);
    await expect(trigger).toBeVisible({ timeout: 20_000 });
    await trigger.click();

    const items = page.locator('.currency-combo-item');
    await expect(items).toHaveCount(5);
    for (const code of ['INR', 'USD', 'GBP', 'EUR', 'AED']) {
      await expect(page.locator('.currency-combo-item', { hasText: code })).toBeVisible();
    }
    // The AED row's own text must be exactly "AED" — the dedup guard
    // (symbol === code) must suppress the would-be-duplicated code.
    const aedItem = page.locator('.currency-combo-item', { hasText: 'AED' });
    await expect(aedItem).toHaveText('AED');
    await aedItem.click();

    // Both desktop and mobile show plain "AED" — there is no shorter
    // "symbol-only" form for this currency than the code itself, so the
    // usual desktop-vs-mobile distinction collapses to the same text on
    // both, by construction (not a gap in the mobile-symbol-only rule).
    await expect(trigger).toContainText('AED');
    await expect(trigger).not.toContainText('AED AED');
  });
});

// ── Source-level regression guard — the exact corruption risk flagged ──
// in the plan: Volume/OI columns and percentage columns must NEVER be
// wired to the money-aware formatter. Grid-level DOM assertions above
// cover Positions/Holdings money columns + one percentage column live;
// this guards Volume/OI (not present in the Positions grid, so not
// practically reachable via the mocked single-row fixture above) and
// documents the import-level separation that makes the corruption risk
// structurally impossible, not just untested-for today.
test.describe('Source-level guard — Volume/OI and percentage columns stay unconverted', () => {
  test('MarketPulse.svelte: Vol/OI columns still use the raw aggCompact import, not the money-aware alias', () => {
    // mkVolCol/mkOiCol wiring moved into data/pulseColumnSets.js (receives aggCompact from MarketPulse).
    const src = readFileSync('src/lib/MarketPulse.svelte', 'utf8') + '\n' + readFileSync('src/lib/data/pulseColumnSets.js', 'utf8');
    // The money-aware alias import.
    expect(src).toMatch(/import\s*\{\s*moneyFmtGrid\s+as\s+aggFmtGrid\s*\}\s*from\s*['"]\$lib\/data\/moneyFmt['"]/);
    // aggCompact is imported separately and still raw (not re-aliased).
    expect(src).toMatch(/import\s*\{[^}]*\baggCompact\b[^}]*\}\s*from\s*['"]\$lib\/format['"]/);
    // mkVolCol / mkOiCol are still called with the raw aggCompact, never
    // the aliased aggFmtGrid.
    expect(src).toMatch(/mkVolCol\(\{[^}]*aggCompact[^}]*\}\)/);
    expect(src).toMatch(/mkOiCol\(\{[^}]*aggCompact[^}]*\}\)/);
  });

  test('PerformancePage.svelte: percentage columns use pctFmtGrid, imported separately from the money alias', () => {
    const src = readFileSync('src/lib/PerformancePage.svelte', 'utf8');
    expect(src).toMatch(/import\s*\{\s*moneyFmtGrid\s+as\s+aggFmtGrid\s*\}\s*from\s*['"]\$lib\/data\/moneyFmt['"]/);
    expect(src).toMatch(/import\s*\{[^}]*\bpctFmtGrid\b[^}]*\}\s*from\s*['"]\$lib\/format['"]/);
  });

  // 2026-12 — operator: "the popup dropdown for currency should have
  // similar color decoration like others with background selected
  // focussed items". `.currency-combo-item` had `:hover` only; a
  // keyboard-focused (Tab/arrow) row got no background at all, unlike
  // Select.svelte's `.rbq-select-option-hl`/`:hover` pair, which this
  // app's other dropdowns already follow. A real-browser `:focus-visible`
  // check is skipped — Chromium's own keyboard-vs-mouse-focus heuristic
  // varies by version/invocation method and isn't worth the flake risk
  // for a one-line CSS addition; this source-level check is a direct,
  // deterministic regression guard instead.
  test('NavCombobox.svelte: .nav-combo-item (shared by the currency list) gets the same background on :focus-visible as on :hover', () => {
    const src = readFileSync('src/lib/NavCombobox.svelte', 'utf8');
    expect(src).toMatch(/\.nav-combo-item:hover,\s*\n\s*\.nav-combo-item:focus-visible\s*\{/);
  });
});
