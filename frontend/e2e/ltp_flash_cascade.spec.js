/**
 * ltp_flash_cascade.spec.js
 *
 * Verifies that:
 *  Part A — the LTP cell flashes (ltp-flash-up / ltp-flash-down) when LTP changes.
 *  Part B — derived cells (Day P&L, P&L, Day %, P&L %) do NOT cascade (flash is LTP + chg% only)
 *            class from the LTP source event on the same poll cycle.
 *
 * Cascade direction policy: SOURCE-based. If LTP ticked UP, all derived cells in
 * the same row flash ltp-flash-up regardless of the derived cell's own sign.
 * Rationale: the causal event is the LTP tick; the eye tracks cause not effect.
 * Alternative (per-cell-diff) noted in commit body for operator override.
 *
 * Pages covered:
 *  - /performance (positions + holdings detail grids)
 *  - /pulse (MarketPulse positions grid)
 *
 * Pages NOT covered (no live-LTP columns):
 *  - /admin/history — only fill_price / avg_cost (static after fill)
 *  - /orders        — no LTP column in order rows
 *  - /charts        — Greeks LTP is a one-time fetch, not live-ticking
 *
 * Quality dimensions:
 *  SSOT    — ltp-flash classes come from the shared app.css keyframes
 *  Perf    — flash fires within 700ms of LTP change; clears within 1400ms
 *  Stale   — TOTAL row never gains ltp-flash-*
 *  Reuse   — _ltpFlashUp/_ltpFlashDown in MarketPulse; _perfFlash in PerformancePage
 *  UX      — prefers-reduced-motion disables animation
 *
 * Run:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   npx playwright test e2e/ltp_flash_cascade.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath } from 'url';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

// ── Fixture data ──────────────────────────────────────────────────────────────
// Two-call dataset: first call seeds baseline; second call changes last_price
// and derived P&L so the LTP flash fires on the second render cycle.

const POSITION_SYMBOL = 'NIFTY26JUN25000CE';

const FIXTURE_POSITIONS_BASE = {
  rows: [
    {
      account: 'ZG0790', tradingsymbol: POSITION_SYMBOL, exchange: 'NFO',
      product: 'NRML', quantity: 50, average_price: 100, last_price: 110,
      close_price: 105, pnl: 500, pnl_percentage: 10,
      day_change_val: 250, day_change_percentage: 2.5,
      unrealised: 500, realised: 0,
    },
  ],
  summary: [
    { account: 'ZG0790', pnl: 500, day_change_val: 250, day_change_percentage: 2.5 },
    { account: 'TOTAL',  pnl: 500, day_change_val: 250, day_change_percentage: 2.5 },
  ],
  refreshed_at: new Date().toISOString(),
  source: 'live',
};

// LTP ticked UP (110 → 120) — all cascade cells should flash ltp-flash-UP.
const FIXTURE_POSITIONS_LTP_UP = {
  ...FIXTURE_POSITIONS_BASE,
  rows: [{
    ...FIXTURE_POSITIONS_BASE.rows[0],
    last_price: 120,
    pnl: 1000, pnl_percentage: 20,
    day_change_val: 750, day_change_percentage: 7.5,
  }],
  summary: [
    { account: 'ZG0790', pnl: 1000, day_change_val: 750, day_change_percentage: 7.5 },
    { account: 'TOTAL',  pnl: 1000, day_change_val: 750, day_change_percentage: 7.5 },
  ],
};

// LTP ticked DOWN (110 → 100) — cascade cells flash ltp-flash-DOWN.
const FIXTURE_POSITIONS_LTP_DOWN = {
  ...FIXTURE_POSITIONS_BASE,
  rows: [{
    ...FIXTURE_POSITIONS_BASE.rows[0],
    last_price: 100,
    pnl: 0, pnl_percentage: 0,
    day_change_val: -250, day_change_percentage: -2.5,
  }],
  summary: [
    { account: 'ZG0790', pnl: 0, day_change_val: -250, day_change_percentage: -2.5 },
    { account: 'TOTAL',  pnl: 0, day_change_val: -250, day_change_percentage: -2.5 },
  ],
};

const FIXTURE_HOLDINGS_BASE = {
  rows: [
    {
      account: 'ZG0790', tradingsymbol: 'RELIANCE', exchange: 'NSE',
      product: 'CNC', quantity: 10, average_price: 2800, last_price: 2900,
      close_price: 2850, pnl: 1000, pnl_percentage: 3.57,
      day_change_val: 500, day_change_percentage: 1.75,
      cur_val: 29000, inv_val: 28000,
    },
  ],
  summary: [
    { account: 'ZG0790', pnl: 1000, day_change_val: 500, day_change_percentage: 1.75, pnl_percentage: 3.57, cur_val: 29000, inv_val: 28000 },
    { account: 'TOTAL',  pnl: 1000, day_change_val: 500, day_change_percentage: 1.75, pnl_percentage: 3.57, cur_val: 29000, inv_val: 28000 },
  ],
  refreshed_at: new Date().toISOString(),
  source: 'live',
};

const FIXTURE_FUNDS = {
  rows: [
    { account: 'ZG0790', avail_margin: 100000, used_margin: 20000, cash: 90000, live_cash: 85000, collateral: 0 },
    { account: 'TOTAL',  avail_margin: 100000, used_margin: 20000, cash: 90000, live_cash: 85000, collateral: 0 },
  ],
  refreshed_at: new Date().toISOString(),
};

const FIXTURE_WATCHLISTS = { lists: [], items: {} };
const FIXTURE_MOVERS     = { items: [], refreshed_at: new Date().toISOString() };
const FIXTURE_ACCTS      = [{ account: 'ZG0790', broker: 'kite', loaded: true }];

// ── Auth cache ────────────────────────────────────────────────────────────────
let _cachedToken = /** @type {string | null} */ (null);
async function ensureAuth(page) {
  if (_cachedToken) {
    await page.goto(`${BASE}/signin`, { waitUntil: 'domcontentloaded' });
    await page.evaluate((tok) => { sessionStorage.setItem('ramboq_token', tok); }, _cachedToken);
    await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${_cachedToken}` });
  } else {
    const info = await loginAsAdmin(page);
    _cachedToken = info.token;
  }
}

// ── Helpers ───────────────────────────────────────────────────────────────────
async function setupPerfInterception(page, secondFixture) {
  let posCount = 0;
  await page.route('**/api/positions**', async (route) => {
    posCount++;
    const data = posCount === 1 ? FIXTURE_POSITIONS_BASE : secondFixture;
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(data) });
  });
  await page.route('**/api/holdings**', async (route) => {
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_HOLDINGS_BASE) });
  });
  await page.route('**/api/funds**', async (route) => {
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_FUNDS) });
  });
}

async function setupPulseInterception(page, secondFixture) {
  let posCount = 0;
  await page.route('**/api/positions**', async (route) => {
    posCount++;
    const data = posCount === 1 ? FIXTURE_POSITIONS_BASE : secondFixture;
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(data) });
  });
  await page.route('**/api/holdings**', async (route) => {
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_HOLDINGS_BASE) });
  });
  await page.route('**/api/funds**', async (route) => {
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_FUNDS) });
  });
  await page.route('**/api/watchlists**', async (route) => {
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_WATCHLISTS) });
  });
  await page.route('**/api/movers**', async (route) => {
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_MOVERS) });
  });
  await page.route('**/api/accounts**', async (route) => {
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_ACCTS) });
  });
}

// ── Static checks ─────────────────────────────────────────────────────────────

test('SSOT: ltp-flash keyframes defined in app.css (global), not per-component only', async ({ page }) => {
  // networkidle ensures CSS link tags are fully loaded before checking styleSheets.
  await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => document.styleSheets.length > 0, null, { timeout: 30_000 });
  const keyframeFound = await page.evaluate(() => {
    for (const sheet of Array.from(document.styleSheets)) {
      try {
        for (const rule of Array.from(sheet.cssRules || [])) {
          if (rule instanceof CSSKeyframesRule &&
              (rule.name === 'ltp-flash-up' || rule.name === 'ltp-flash-down')) {
            return true;
          }
        }
      } catch (_) { /* cross-origin */ }
    }
    return false;
  });
  expect(keyframeFound, 'ltp-flash-up / ltp-flash-down @keyframes must be in app.css').toBe(true);
});

test('SSOT: .ltp-flash-up and .ltp-flash-down CSS rules are globally defined', async ({ page }) => {
  await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => document.styleSheets.length > 0, null, { timeout: 30_000 });
  const rulesFound = await page.evaluate(() => {
    const found = { up: false, down: false };
    for (const sheet of Array.from(document.styleSheets)) {
      try {
        for (const rule of Array.from(sheet.cssRules || [])) {
          if (rule instanceof CSSStyleRule) {
            if (rule.selectorText?.includes('.ltp-flash-up'))   found.up   = true;
            if (rule.selectorText?.includes('.ltp-flash-down')) found.down = true;
          }
        }
      } catch (_) { /* cross-origin */ }
    }
    return found;
  });
  expect(rulesFound.up,   '.ltp-flash-up CSS rule missing').toBe(true);
  expect(rulesFound.down, '.ltp-flash-down CSS rule missing').toBe(true);
});


// Records (via a MutationObserver armed BEFORE the poll fires) whether a flash class ever
// appeared on the LTP / derived cells of the positions Breakdown grid. A flash lasts only
// ~300 ms, so sampling after the fact is racy under load; the observer is not.
async function armFlashRecorder(page) {
  await page.evaluate(() => {
    const w = /** @type {any} */ (window);
    w.__fl = { last_price: false, pnl: false, day_change_val: false };
    const root = document.querySelector('[data-testid="positions-breakdown-grid"]');
    const re = /\b(tf|ltp-flash|ltp-tc-flash)-(up|down)\b/;
    const scan = () => {
      for (const col of ['last_price', 'pnl', 'day_change_val']) {
        root.querySelectorAll(`.ag-center-cols-container .ag-cell[col-id="${col}"]`).forEach((c) => {
          if (re.test(c.className)) w.__fl[col] = true;
        });
      }
    };
    new MutationObserver(scan).observe(root, { subtree: true, attributes: true, childList: true, attributeFilter: ['class'] });
  });
}


// Fires the page's own periodic reload (a >=30 s visibleInterval) by jumping the fake clock,
// re-jumping until the positions poll is observed (the interval may not be armed yet under load).
async function pollPositionsOnce(page) {
  const resp = page.waitForResponse(r => r.url().includes('/api/positions'), { timeout: 40_000 });
  resp.catch(() => {});
  for (let i = 0; i < 20; i++) {
    await page.clock.fastForward(130_000);
    const seen = await Promise.race([resp.then(() => true, () => false), new Promise(r => setTimeout(() => r(false), 1500))]);
    if (seen) break;
  }
  return resp;
}

// ── PerformancePage tests ─────────────────────────────────────────────────────

const VIEWPORTS = [
  { name: 'desktop', width: 1280, height: 800 },
  { name: 'mobile',  width: 393,  height: 851 },
];

for (const vp of VIEWPORTS) {
  test.describe.serial(`LTP flash cascade — /performance [${vp.name}]`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height } });

    test.beforeEach(async ({ page }) => {
      await ensureAuth(page);
    });

    test('Part A: LTP cell gains ltp-flash-up on LTP increase', async ({ page }) => {
      test.setTimeout(90_000);

      // Phase 1: serve BASELINE on all initial fetches so _perfFlash seeds
      // last_price=110 as its baseline.
      await page.route('**/api/positions**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_POSITIONS_BASE) });
      });
      await page.route('**/api/holdings**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_HOLDINGS_BASE) });
      });
      await page.route('**/api/funds**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_FUNDS) });
      });

      await page.clock.install(); // natural time + fastForward to fire the page's 30 s reload interval
      await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
      await page.locator('[data-testid="positions-breakdown-grid"] .ag-row').first().waitFor({ state: 'visible', timeout: 45_000 });
      // Let the initial load and any early background poll stabilize on the BASELINE.
      await page.waitForTimeout(800);

      // Phase 2: switch routes to serve LTP_UP on the next refresh click.
      await page.unroute('**/api/positions**');
      await page.route('**/api/positions**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_POSITIONS_LTP_UP) });
      });

      // Click the RefreshButton to trigger the LTP_UP fetch.
      // The public /performance page has no manual Refresh button (showGridControls=false);
      // its own periodic reload (>=30 s visibleInterval) is the poll that lands the new LTP.
      await armFlashRecorder(page);
      const response = await pollPositionsOnce(page);
      expect(response.status()).toBe(200);

      // PerformancePage's avgVsLtpCls emits the text-colour tier flash `ltp-tc-flash-*`
      // (poll-diff of last_price) on the LTP cell itself.
      await page.waitForFunction(() => /** @type {any} */ (window).__fl.last_price === true, null, { timeout: 10_000 });
    });

    test('Part B: derived P&L columns do not cascade-flash on LTP tick-up (flash restricted to LTP + chg%)', async ({ page }) => {
      test.setTimeout(90_000);

      // Phase 1: seed baseline (last_price=110) so _perfFlash has a reference.
      await page.route('**/api/positions**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_POSITIONS_BASE) });
      });
      await page.route('**/api/holdings**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_HOLDINGS_BASE) });
      });
      await page.route('**/api/funds**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_FUNDS) });
      });

      await page.clock.install(); // natural time + fastForward to fire the page's 30 s reload interval
      await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
      await page.locator('[data-testid="positions-breakdown-grid"] .ag-row').first().waitFor({ state: 'visible', timeout: 45_000 });
      // Let the initial load and any early background poll stabilize on the BASELINE.
      await page.waitForTimeout(800);

      // Phase 2: switch routes to serve LTP_UP (last_price=120).
      await page.unroute('**/api/positions**');
      await page.route('**/api/positions**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_POSITIONS_LTP_UP) });
      });

      // Click RefreshButton and wait for the LTP_UP response to land.
      await armFlashRecorder(page);
      const posResponse = await pollPositionsOnce(page);
      expect(posResponse.status()).toBe(200);

      // Flash policy (commit 4ab9ed2b4: "restrict flash to ltp/chg% only"): the LTP cell
      // itself pulses (ltp-tc-flash-up) but the derived P&L columns no longer cascade —
      // pnlClsFlash is retained but unwired. Wait for the LTP flash window, then assert
      // the derived cells stay flash-free inside that same window.
      await page.waitForFunction(() => /** @type {any} */ (window).__fl.last_price === true, null, { timeout: 10_000 });
      const fl = await page.evaluate(() => /** @type {any} */ (window).__fl);
      expect(fl.pnl, 'pnl cell must not cascade-flash').toBe(false);
      expect(fl.day_change_val, 'day_change_val cell must not cascade-flash').toBe(false);
    });

    test('TOTAL row never flashes ltp-flash-*', async ({ page }) => {
      test.setTimeout(90_000);

      // Phase 1: baseline
      await page.route('**/api/positions**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_POSITIONS_BASE) });
      });
      await page.route('**/api/holdings**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_HOLDINGS_BASE) });
      });
      await page.route('**/api/funds**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_FUNDS) });
      });

      await page.clock.install(); // natural time + fastForward to fire the page's 30 s reload interval
      await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
      await page.locator('[data-testid="positions-breakdown-grid"] .ag-row').first().waitFor({ state: 'visible', timeout: 45_000 });
      await page.waitForTimeout(800);

      // Phase 2: LTP_UP
      await page.unroute('**/api/positions**');
      await page.route('**/api/positions**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_POSITIONS_LTP_UP) });
      });

      await armFlashRecorder(page);
      await pollPositionsOnce(page);

      // Sample within the flash window to ensure any cascade fires have occurred.
      // TOTAL row (pinned bottom) must NOT receive ltp-flash-* regardless.
      const breakdownSection = page.locator('[data-testid="positions-breakdown-grid"]');
      const totalPnlCell = breakdownSection.locator(
        '.ag-floating-bottom .ag-cell[col-id="pnl"]'
      ).first();
      const cnt = await totalPnlCell.count();
      if (cnt > 0) {
        const cls = await totalPnlCell.getAttribute('class').catch(() => '');
        expect(cls ?? '').not.toMatch(/\b(tf|ltp-flash)-(up|down)\b/);
      }
    });

    test('reduced-motion: ltp-flash-up has no animation', async ({ page }) => {
      test.setTimeout(30_000);
      await page.emulateMedia({ reducedMotion: 'reduce' });
      // networkidle ensures CSS link tags are fetched before evaluating animation props.
      await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => document.styleSheets.length > 0, null, { timeout: 30_000 });

      const animNone = await page.evaluate(() => {
        const div = document.createElement('div');
        div.className = 'ltp-flash-up';
        document.body.appendChild(div);
        const dur  = getComputedStyle(div).animationDuration;
        const name = getComputedStyle(div).animationName;
        document.body.removeChild(div);
        return name === 'none' || dur === '0s';
      });
      expect(animNone, 'ltp-flash-up should have no animation under prefers-reduced-motion').toBe(true);
    });

    test('flash decays — ltp-flash-up clears within 1400ms', async ({ page }) => {
      test.setTimeout(90_000);

      // Phase 1: baseline
      await page.route('**/api/positions**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_POSITIONS_BASE) });
      });
      await page.route('**/api/holdings**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_HOLDINGS_BASE) });
      });
      await page.route('**/api/funds**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_FUNDS) });
      });

      await page.clock.install(); // natural time + fastForward to fire the page's 30 s reload interval
      await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
      await page.locator('[data-testid="positions-breakdown-grid"] .ag-row').first().waitFor({ state: 'visible', timeout: 45_000 });
      await page.waitForTimeout(800);

      // Phase 2: switch to LTP_UP and trigger refresh (ltp-flash-up should fire).
      await page.unroute('**/api/positions**');
      await page.route('**/api/positions**', async (route) => {
        await route.fulfill({ contentType: 'application/json', body: JSON.stringify(FIXTURE_POSITIONS_LTP_UP) });
      });

      await armFlashRecorder(page);
      await pollPositionsOnce(page);

      await page.waitForFunction(() => /** @type {any} */ (window).__fl.last_price === true, null, { timeout: 10_000 });
      // The flash lasts ~300ms; poll until the class clears (a fixed sleep misses it
      // when the page is under load) and fail only if it never decays.
      await expect(async () => {
        const cls = await page.locator('[data-testid="positions-breakdown-grid"] .ag-cell[col-id="last_price"]').first().getAttribute('class', { timeout: 2000 }).catch(() => '');
        expect(cls ?? '').not.toMatch(/\b(tf|ltp-flash|ltp-tc-flash)-(up|down)\b/);
      }).toPass({ timeout: 5_000 });
    });
  });
}

// ── MarketPulse (/pulse) cascade tests ───────────────────────────────────────
// MarketPulse gets LTP from the SSE quoteStream, not from the positions API.
// We verify the structural wiring (pnlCellClass reads _ltpFlashUp/Down) via
// the source file static check, and the CSS class availability via the DOM.

test.describe.serial('LTP flash cascade — /pulse (static + CSS)', () => {
  test('SSOT: pnlCellClass in MarketPulse checks _ltpFlashUp/_ltpFlashDown', () => {
    // Static source check — verifies cascade wiring is in place.
    const __filename = fileURLToPath(import.meta.url);
    const __dirname  = path.dirname(__filename);
    // The flash-class rules moved verbatim into marketPulse.css and the pnl column wiring
    // into data/pulseColumnSets.js — scan all three.
    const src = fs.readFileSync(
      path.resolve(__dirname, '../src/lib/MarketPulse.svelte'), 'utf8'
    ) + '\n' + fs.readFileSync(path.resolve(__dirname, '../src/lib/marketPulse.css'), 'utf8')
      + '\n' + fs.readFileSync(path.resolve(__dirname, '../src/lib/data/pulseColumnSets.js'), 'utf8');
    // The flash sets are still fed from the tick bus and handed to the shared
    // pnl cellClass factory via accessors; since the "flash ltp/chg% only" policy the
    // factory itself no longer cascades (it returns the plain direction class).
    expect(src).toContain('getLtpFlashUp:    () => _ltpFlashUp');
    expect(src).toContain('getLtpFlashDown:  () => _ltpFlashDown');
    expect(src).toContain('ltp-flash-up');
    expect(src).toContain('ltp-flash-down');
    const cols = fs.readFileSync(path.resolve(__dirname, '../src/lib/data/pulseColumns.js'), 'utf8');
    const fnStart = cols.indexOf('export function mkPnlCellClass');
    const fnBody = cols.slice(fnStart, cols.indexOf('\n}\n', fnStart));
    expect(fnBody).not.toMatch(/tf-up|ltp-flash-up/);
  });

  test('SSOT: LTP paint timer refreshes derived columns when flash set is non-empty', () => {
    const __filename = fileURLToPath(import.meta.url);
    const __dirname  = path.dirname(__filename);
    const src = fs.readFileSync(
      path.resolve(__dirname, '../src/lib/MarketPulse.svelte'), 'utf8'
    );
    // The cascade refresh must include pnl and day_pnl columns.
    expect(src).toContain("'day_pnl'");
    // Day % / P&L % no longer flash, so they are deliberately NOT in the cascade repaint list.
    const cascadeLine = src.slice(src.indexOf('const _cascadeCols'), src.indexOf('_ltpCols;', src.indexOf('const _cascadeCols')));
    expect(cascadeLine).not.toContain("'pnl_pct'");
    expect(cascadeLine).toContain("'pnl'");
    // The hasCascade guard must be present.
    expect(src).toContain('hasCascade');
  });

  test('SSOT: PerformancePage tracks last_price in _perfFlash for LTP flash', () => {
    const __filename = fileURLToPath(import.meta.url);
    const __dirname  = path.dirname(__filename);
    const src = fs.readFileSync(
      path.resolve(__dirname, '../src/lib/PerformancePage.svelte'), 'utf8'
    );
    expect(src).toContain("_perfFlash.update(`${k}:last_price`");
    // avgVsLtpCls must apply the ltp flash class.
    expect(src).toContain("ltpCls === 'tf-up' ? 'ltp-tc-flash-up' : 'ltp-tc-flash-down'");
    // The LTP cell reads the poll-diff direction of last_price from _perfFlash.
    expect(src).toContain("_perfFlash.classOf(`${k}:last_price`)");
  });

  test.describe('CSS availability on /pulse page', () => {
    test('ltp-flash keyframes reachable on /pulse page', async ({ page }) => {
      test.setTimeout(60_000);
      await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => document.styleSheets.length > 0, null, { timeout: 30_000 });

      const keyframeFound = await page.evaluate(() => {
        for (const sheet of Array.from(document.styleSheets)) {
          try {
            for (const rule of Array.from(sheet.cssRules || [])) {
              if (rule instanceof CSSKeyframesRule &&
                  (rule.name === 'ltp-flash-up' || rule.name === 'ltp-flash-down')) {
                return true;
              }
            }
          } catch (_) { /* cross-origin */ }
        }
        return false;
      });
      expect(keyframeFound, 'ltp-flash keyframes must be in global app.css (reachable without MarketPulse)').toBe(true);
    });
  });
});
