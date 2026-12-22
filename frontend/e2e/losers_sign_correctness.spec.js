/**
 * Regression spec: Losers grid must render the Chg % as NEGATIVE
 * (with a leading `-` or Unicode minus `−`).
 *
 * Why: Operator reported (2026-07-03) that SIEMENS showed +50% in the Losers
 * grid. Investigation confirmed backend + moversStore + column defs all
 * preserve sign end-to-end (SIEMENS was actually -1.06% in the DB snapshot,
 * not +50%), so the report was a stale display, not a code bug. This spec
 * locks the correctness invariant so any future sign-flip (e.g. accidental
 * `Math.abs(change_pct)` in a cell renderer, or a `directional()` misapplied
 * to the left-grid Day % column) is caught at CI.
 *
 * Uses INFY / RELIANCE / TCS / etc (all in FO_UNDERLYINGS) so the 'underlying'
 * mover tab is auto-selected — same left-grid Chg % column definition
 * (`left_change_pct` reading raw signed `change_pct` with `pctFmtGrid`) that
 * renders SIEMENS on the midcap tab. Assertions target the DOM text (the
 * exact thing the operator sees) rather than symbol-substring matching so
 * rows without hydrated symbol data still exercise the correctness invariant.
 *
 * Mocked payload:
 *   INFY     = -50%  → must render "-50.00%" in Losers grid
 *   RELIANCE = +50%  → must render "50.00%" in Winners grid (no leading `-`)
 *
 * Five quality dimensions:
 *   SSOT     — one truth (backend change_pct signed) preserved through to grid
 *   Perf     — no extra fetches; single mock covers the whole grid
 *   Stale    — no localStorage residue survives (test clears storage)
 *   Reuse    — mock pattern reused from movers_winners_losers_regression.spec.js
 *   UX       — Chg % cell text starts with `-` (ASCII) or `−` (U+2212) for losers,
 *              starts with a digit for winners; no cross-bucket sign contamination
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';
import { mockInstrumentMaster, DEFAULT_INSTRUMENTS } from './fixtures/instrumentMaster.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

// Sign regexes over the concatenated ag-Grid row text.
//   NEG_RE  — matches a negative percentage (e.g. "…-50.00%…" or "…−50.00%…").
//   POS_RE  — matches a positive percentage (e.g. "…50.00%…").
//             Non-numeric, non-minus prefix required so "-50%" doesn't match.
const NEG_RE = /[-−]\d+\.\d+%/;
const POS_RE = /(?:^|[^0-9\-−])\d+\.\d+%/;

async function signIn(page) {
  await loginAsAdmin(page);
}

async function mockMovers(page) {
  const make = (sym, pct, last, prev) => ({
    tradingsymbol:  sym,
    exchange:       'NSE',
    last_price:     last,
    previous_close: prev,
    change_pct:     pct,
    peak_pct:       Math.abs(pct) + 0.1,
    sticky:         false,
  });

  // Underlying-tab symbols (FO_UNDERLYINGS in indexConstituents.js) so they
  // auto-land in the default 'underlying' tab without a tab click.
  const movers = [
    // Losers (negative change_pct) — leader has the largest magnitude.
    make('INFY',     -50, 1000, 2000),
    make('WIPRO',    -30,  350,  500),
    make('HCLTECH',   -5,  950, 1000),
    // Winners (positive change_pct).
    make('RELIANCE',  50, 3000, 2000),
    make('TCS',       30, 2600, 2000),
    make('HDFCBANK',   5, 1050, 1000),
  ];

  // The full mocked /pulse surface (book, instrument master, watchlist) around these movers.
  // No positions: the mover rows must price from the movers payload alone. The default
  // book carries its own RELIANCE LTP, which would override the mover's 50% move.
  await mockPulseSurface(page, { movers, rows: [] });
  // The Underlying tab only lists symbols the instrument master knows as underlyings.
  // Add an equity row for every mocked mover, so losers and winners both populate.
  const known = new Set(DEFAULT_INSTRUMENTS.map((i) => i.s));
  const equities = movers
    .filter((m) => !known.has(m.tradingsymbol))
    .map((m) => ({ s: m.tradingsymbol, e: 'NSE', t: 'EQ', ls: 1, ts: 0.05, u: m.tradingsymbol, x: null, k: 0 }));
  await mockInstrumentMaster(page, { items: [...DEFAULT_INSTRUMENTS, ...equities] });
  // Mover rows take LTP and prior close from the quote batch. The pulse env's default
  // answers unknown keys with 25,100, which flips the Chg % sign. Serve each mover's own
  // last_price and previous_close so the mocked sign is the one under test.
  await page.route('**/api/quote/batch', async (route) => {
    let keys = [];
    try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
    const items = keys.map((k) => {
      const [exchange, tradingsymbol] = String(k).split(':');
      const m = movers.find((x) => x.tradingsymbol === tradingsymbol);
      return m
        ? { exchange, tradingsymbol, ltp: m.last_price, close: m.previous_close }
        : { exchange, tradingsymbol, ltp: 100, close: 100 };
    });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
  });
}

/** Returns raw text content of all rows in a bucket. */
async function bucketRowTexts(page, cls) {
  // Join cells with a space: allTextContents() concatenates them, so an LTP ending in a
  // digit runs into the Chg % ("3,000.0050.00%") and the sign-prefix regexes cannot see it.
  return await page.locator(`${cls} .ag-center-cols-container .ag-row`).evaluateAll((rows) =>
    rows.map((r) => Array.from(r.querySelectorAll('.ag-cell')).map((c) => (c.textContent || '').trim()).join(' ')));
}

/** Clear any residual mover cache before navigation. */
async function clearMoverCache(page) {
  await page.addInitScript(() => {
    try {
      sessionStorage.removeItem('mp.selectedShow');
      for (const k of Object.keys(localStorage)) {
        if (k.startsWith('rbq.cache.md.movers')) localStorage.removeItem(k);
      }
    } catch (_) { /* noop */ }
  });
}

/** Core sign-correctness assertions, shared between desktop + mobile. */
function assertSignCorrectness(loserTexts, winnerTexts) {
  // Perf: got at least one row on each side.
  expect(loserTexts.length,  'Losers grid must have >= 1 row').toBeGreaterThanOrEqual(1);
  expect(winnerTexts.length, 'Winners grid must have >= 1 row').toBeGreaterThanOrEqual(1);

  // SSOT — every Losers row MUST render a negative Chg %.
  // Direct answer to operator's report ("SIEMENS 50% in losers — should be
  // negative"). If any losers row renders a positive Chg %, this fails.
  for (let i = 0; i < loserTexts.length; i++) {
    const t = loserTexts[i];
    expect(
      NEG_RE.test(t),
      `Losers row ${i} MUST have a negative Chg % (text: "${t}")`
    ).toBe(true);
  }

  // SSOT — every Winners row MUST render a positive Chg % (no leading minus).
  for (let i = 0; i < winnerTexts.length; i++) {
    const t = winnerTexts[i];
    expect(
      NEG_RE.test(t),
      `Winners row ${i} MUST NOT have a negative Chg % (text: "${t}")`
    ).toBe(false);
    expect(
      POS_RE.test(t),
      `Winners row ${i} MUST have a positive Chg % (text: "${t}")`
    ).toBe(true);
  }

  // Explicit magnitude check — the leader in each bucket is the -50 / +50 row.
  // Catches the specific operator report ("50% in losers should be negative").
  const hasMinusFifty = loserTexts.some(t => /[-−]50\.00%/.test(t));
  const hasPlusFifty  = winnerTexts.some(t => /(?:^|[^0-9\-−])50\.00%/.test(t));
  expect(hasMinusFifty, 'Losers must include a -50.00% row (top loser from mock)').toBe(true);
  expect(hasPlusFifty,  'Winners must include a 50.00% row (top winner from mock)').toBe(true);

  // Cross-bucket contamination check — a -50% row must never appear in Winners,
  // and a +50% row must never appear in Losers.
  const negFiftyInWinners = winnerTexts.some(t => /[-−]50\.00%/.test(t));
  const posFiftyInLosers  = loserTexts.some(t => {
    // Exclude the negative "-50.00%" substring by requiring no leading `-` / `−`.
    return /(?:^|[^0-9\-−])50\.00%/.test(t);
  });
  expect(negFiftyInWinners, 'Winners must NEVER contain a -50.00% row').toBe(false);
  expect(posFiftyInLosers,  'Losers must NEVER contain a positive 50.00% row').toBe(false);
}

test.describe('Movers sign-correctness: Losers render negative Chg %, Winners render positive', () => {
  test('desktop — Losers rows all show negative Chg %; Winners rows all show positive Chg %', async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1440, height: 900 });

    await signIn(page);
    await mockMovers(page);
    await clearMoverCache(page);

    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });

    // Wait for both grids populated.
    await expect(
      page.locator('.mp-bucket-losers  .ag-center-cols-container .ag-row').first()
    ).toBeVisible({ timeout: 60_000 });
    await expect(
      page.locator('.mp-bucket-winners .ag-center-cols-container .ag-row').first()
    ).toBeVisible({ timeout: 60_000 });

    const loserTexts  = await bucketRowTexts(page, '.mp-bucket-losers');
    const winnerTexts = await bucketRowTexts(page, '.mp-bucket-winners');

    console.log(`[desktop] losers=${loserTexts.length} winners=${winnerTexts.length}`);
    for (let i = 0; i < loserTexts.length; i++) console.log(`  [L${i}]`, loserTexts[i]);
    for (let i = 0; i < winnerTexts.length; i++) console.log(`  [W${i}]`, winnerTexts[i]);

    assertSignCorrectness(loserTexts, winnerTexts);
  });

  test('mobile portrait — sign-correctness holds on stacked layout', async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 390, height: 844 });

    await signIn(page);
    await mockMovers(page);
    await clearMoverCache(page);

    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });

    await expect(
      page.locator('.mp-bucket-losers  .ag-center-cols-container .ag-row').first()
    ).toBeVisible({ timeout: 60_000 });
    await expect(
      page.locator('.mp-bucket-winners .ag-center-cols-container .ag-row').first()
    ).toBeVisible({ timeout: 60_000 });

    const loserTexts  = await bucketRowTexts(page, '.mp-bucket-losers');
    const winnerTexts = await bucketRowTexts(page, '.mp-bucket-winners');

    console.log(`[mobile] losers=${loserTexts.length} winners=${winnerTexts.length}`);

    assertSignCorrectness(loserTexts, winnerTexts);
  });
});
