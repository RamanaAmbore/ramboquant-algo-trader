/**
 * NavStrip Exp P&L pill (P:4) — freeze-on-gap guard (real-money fix, 2026-12-14).
 *
 * Live incident: the pill was observed flickering between a correct
 * whole-book total (+14.68L) and a wildly wrong one (−1.12Cr). Root cause —
 * `portfolioStore.svelte.js`'s `_posAgg` accumulated `posTotal.exp_pnl` as a
 * SILENT PARTIAL SUM: any still-OPEN F&O leg whose own `exp_pnl` resolved to
 * null this cycle (its valuation anchor — the underlying spot, via
 * `_rootSpotCache` — hadn't resolved yet, a transient tick/poll race) was
 * simply skipped from the running sum, with nothing marking the shown figure
 * as incomplete.
 *
 * This spec reproduces that exact shape through the REAL mounted component
 * (NavStrip's P pill, `.ps-exp`), mocking `/api/positions` to serve:
 *   cycle 1 — TWO open F&O legs on two DIFFERENT roots, both resolving
 *             (a real, complete whole-book total).
 *   cycle 2+ — the SAME two legs, but one root's `underlying_ltp` drops to 0
 *             (and `/api/quote/batch` is mocked to NEVER supply a live spot
 *             for any key), so that leg's own `exp_pnl` resolves to null.
 *
 * Both roots are synthetic, never-before-seen strings (ZQATESTA/ZQATESTB) —
 * deliberately NOT a real index (NIFTY/BANKNIFTY have a hardcoded
 * INDEX_LTP_KEY spot-key path) or a liquid NSE/MCX name, so there is no
 * possibility of a REAL live broker tick arriving for either root and
 * contaminating the "always resolves via underlying_ltp fallback" premise
 * this spec depends on.
 *
 * Assertions:
 *   1. Cycle 1's rendered total (both legs resolved) differs from a
 *      SEPARATE page that only ever had leg 1 — proving leg 2 genuinely
 *      contributed real value to the complete total (not a vacuous test).
 *   2. Cycle 2's rendered total is BYTE-IDENTICAL to cycle 1's — the pill is
 *      FROZEN at the last complete total, not recomputed from the gappy
 *      partial sum.
 *   3. Cycle 2's rendered total is NOT what the "leg 1 only" page shows —
 *      i.e. the pill is not silently showing the dangerous partial sum
 *      (which would equal leg 1's own contribution alone).
 *   4. Cycle 2's pill carries the `.ps-exp-stale` visual indicator and a
 *      `title` containing `STALE@` — the operator-visible staleness marker.
 *   5. Cycle 1's pill carries NEITHER the stale class nor the stale title —
 *      the normal (gap-free) case renders exactly as before this fix.
 *
 * Run:
 *   cd frontend && npx playwright test navstrip_exp_pnl_freeze_on_gap --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 20_000;

const MARKET_OPEN = {
  nse_open: true,
  mcx_open: true,
  any_open: true,
  is_holiday: false,
};

/**
 * One synthetic open F&O leg. Roots are deliberately fake (ZQATESTA/
 * ZQATESTB) so no real broker tick can ever arrive for them — see the file
 * header for why this matters.
 *
 * @param {string} sym
 * @param {{ qty: number, avg: number, last: number, underlyingLtp: number }} o
 */
function leg(sym, { qty, avg, last, underlyingLtp }) {
  return {
    account: 'ZG0790',
    tradingsymbol: sym,
    exchange: 'NFO',
    product: 'NRML',
    quantity: qty,
    average_price: avg,
    last_price: last,
    prev_close: last,
    pnl: (last - avg) * qty,
    pnl_percentage: 0,
    day_change_val: 0,
    day_change_percentage: 0,
    realised: 0,
    overnight_quantity: qty,
    underlying_ltp: underlyingLtp,
    underlying_anchor_contract: null,
  };
}

// Leg 1 — stays healthy on EVERY cycle in every scenario below. ITM by
// construction (spot 3000 > strike 2500) so it contributes a real, nonzero
// exp_pnl: intrinsic (3000-2500=500) − avg_cost(100) × qty(50) = ₹20,000.
const LEG1_HEALTHY = () => leg('ZQATESTA27JAN2500CE', { qty: 50, avg: 100, last: 150, underlyingLtp: 3000 });
// Leg 2 — healthy only in cycle 1 of the "gap" scenario. ITM by
// construction (spot 1500 < strike 1800, a put) — intrinsic
// (1800-1500=300) − avg_cost(80) × qty(25) = ₹5,500.
const LEG2_HEALTHY = () => leg('ZQATESTB27JAN1800PE', { qty: 25, avg: 80, last: 60, underlyingLtp: 1500 });
// Leg 2 — gappy (underlying_ltp dropped to 0, simulating a transient
// root-spot-cache miss) from cycle 2 onward.
const LEG2_GAPPY = () => leg('ZQATESTB27JAN1800PE', { qty: 25, avg: 80, last: 60, underlyingLtp: 0 });

/**
 * Installs the shared mocks (market status open; batchQuote NEVER supplies
 * a live spot for any key, so every root falls through to the position
 * row's own `underlying_ltp`; empty holdings/funds) plus a sequenced
 * `/api/positions` mock — call 1 serves `sequence[0]`, every call after
 * that serves `sequence[sequence.length - 1]` (so the gap, once it starts,
 * persists for every subsequent poll, matching a real stuck anchor).
 *
 * @param {import('@playwright/test').Page} page
 * @param {Array<any[]>} sequence
 */
async function installMocks(page, sequence) {
  // Route patterns are REGEXES, not globs — confirmed via a network-trace
  // diagnostic that this app's real requests carry a trailing slash
  // (`/api/positions/`, `/api/holdings/`, `/api/funds/`) while
  // `/api/market/status` has none; a glob pattern like `**/api/positions*`
  // does NOT match a trailing-slash path (the final `*` can't also absorb
  // the "nothing after it" case), so every mock below silently missed and
  // the REAL dev backend's REAL account data rendered instead — exactly
  // what happened on the first run of this spec. `\/?` tolerates either.
  await page.route(/\/api\/market\/status\/?(\?.*)?$/, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(MARKET_OPEN) })
  );

  await page.route(/\/api\/quote\/batch\/?(\?.*)?$/, async (route) => {
    let keys = [];
    try { keys = route.request().postDataJSON()?.keys || []; } catch { /* no body */ }
    const items = keys.map((k) => {
      const colonIdx = k.indexOf(':');
      const exchange = colonIdx >= 0 ? k.slice(0, colonIdx) : 'NSE';
      const tradingsymbol = colonIdx >= 0 ? k.slice(colonIdx + 1) : k;
      // ltp: 0 — NEVER supply a usable live spot, for ANY key. This is what
      // forces _rootSpotCache to fall through to the position row's own
      // `underlying_ltp`, which is the field this spec actually controls.
      return { exchange, tradingsymbol, ltp: 0, close: 0, open: 0, change: 0, change_pct: 0, volume: 0, oi: 0 };
    });
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ refreshed_at: new Date().toISOString(), as_of: new Date().toISOString(), items }),
    });
  });

  // Deterministic stepping (no poll-cadence race): the response index only
  // moves when the test calls `advance()`, never on the poller's own timing.
  let idx = 0;
  await page.route(/\/api\/positions\/?(\?.*)?$/, (route) => {
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        rows: sequence[idx],
        summary: [],
        refreshed_at: new Date().toISOString(),
        stale_accounts: [],
      }),
    });
  });
  const advance = () => { idx = Math.min(idx + 1, sequence.length - 1); };

  await page.route(/\/api\/holdings\/?(\?.*)?$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), stale_accounts: [] }),
    })
  );

  await page.route(/\/api\/funds\/?(\?.*)?$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ rows: [], refreshed_at: new Date().toISOString(), stale_accounts: [] }),
    })
  );
  return { advance };
}

/** @param {import('@playwright/test').Page} page */
function expPill(page) {
  return page.locator('.ps-strip').first().locator('.ps-agg').first().locator('.ps-exp').first();
}

test.describe('NavStrip Exp P&L pill — freeze-on-gap (Fix 1, real-money)', () => {
  test.setTimeout(45_000);

  test('a gappy cycle freezes the pill at the last complete total, with a visible staleness indicator — never the dangerous partial sum', async ({ page }, testInfo) => {
    // ── Reference page: leg 1 only, every cycle. This is EXACTLY what the
    // dangerous partial sum would render once leg 2 goes null — captured
    // first so later assertions can prove cycle 2 of the gap scenario does
    // NOT silently fall back to it.
    const refContext = await page.context().browser().newContext();
    const refPage = await refContext.newPage();
    await loginAsAdmin(refPage);
    await installMocks(refPage, [[LEG1_HEALTHY()]]);
    await refPage.goto('/dashboard');
    await expect(expPill(refPage)).toBeVisible({ timeout: TIMEOUT });
    await refPage.waitForTimeout(2_000);
    const leg1OnlyText = (await expPill(refPage).textContent())?.trim();
    await refContext.close();
    expect(leg1OnlyText, 'reference (leg 1 only) pill must render a value').toBeTruthy();

    // ── Scenario page: cycle 1 = both legs healthy (complete); cycle 2+ =
    // leg 2 gapped (underlying_ltp dropped to 0).
    await loginAsAdmin(page);
    const { advance } = await installMocks(page, [
      [LEG1_HEALTHY(), LEG2_HEALTHY()],
      [LEG1_HEALTHY(), LEG2_GAPPY()],
    ]);
    await page.goto('/dashboard');
    await expect(expPill(page)).toBeVisible({ timeout: TIMEOUT });

    // Cycle 1 — let the first poll settle, capture the COMPLETE total.
    await page.waitForTimeout(2_000);
    const cycle1Text = (await expPill(page).textContent())?.trim();
    const cycle1Stale = await expPill(page).evaluate((el) => el.classList.contains('ps-exp-stale'));
    const cycle1Title = await expPill(page).getAttribute('title');

    expect(cycle1Text, 'cycle 1 pill must render a value').toBeTruthy();
    // Assertion 1 — leg 2 genuinely contributed: the two-leg total differs
    // from the leg-1-only reference. (If this ever fails, the test fixture
    // itself needs adjusting — leg 2's own contribution must be nonzero.)
    expect(cycle1Text, 'two-leg total must differ from the leg-1-only reference — otherwise leg 2 contributed nothing and this test proves nothing').not.toBe(leg1OnlyText);
    // Assertion 5 — the normal (gap-free) cycle shows no staleness markers.
    expect(cycle1Stale, 'cycle 1 (gap-free) must NOT carry the stale class').toBe(false);
    expect(cycle1Title, 'cycle 1 (gap-free) must NOT carry a STALE@ title').toBeFalsy();

    // Cycle 2+ — the book-poller's 5s foreground cadence should have fired
    // at least once more by now, serving the gappy response.
    advance();
    await expect(expPill(page)).toHaveClass(/ps-exp-stale/, { timeout: 15_000 });
    const cycle2Text = (await expPill(page).textContent())?.trim();
    const cycle2Stale = await expPill(page).evaluate((el) => el.classList.contains('ps-exp-stale'));
    const cycle2Title = await expPill(page).getAttribute('title');

    // Assertion 2 — frozen at the last complete total, byte-identical.
    expect(cycle2Text, 'a gappy cycle must freeze the pill at the EXACT last complete total').toBe(cycle1Text);
    // Assertion 3 — never silently falls back to the dangerous partial sum.
    expect(cycle2Text, 'a gappy cycle must NEVER show the dangerous partial sum (leg 1 alone)').not.toBe(leg1OnlyText);
    // Assertion 4 — the operator-visible staleness indicator is present.
    expect(cycle2Stale, 'a gappy cycle must carry the .ps-exp-stale visual indicator').toBe(true);
    expect(cycle2Title, 'a gappy cycle must carry a STALE@ title').toContain('STALE@');

    testInfo.attach('navstrip-exp-pnl-values', {
      body: JSON.stringify({ leg1OnlyText, cycle1Text, cycle2Text, cycle1Stale, cycle2Stale, cycle2Title }),
      contentType: 'application/json',
    });
  });
});
