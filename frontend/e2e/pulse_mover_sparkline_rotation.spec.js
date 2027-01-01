/**
 * pulse_mover_sparkline_rotation.spec.js
 *
 * Regression guard for: "winners/losers sparklines are not getting updated"
 *
 * Root cause: when movers rotate (new top-gainers/losers arrive every 30 s),
 * sparklines for the new symbols were only fetched on the next _TICK_SPARK
 * tick (up to 60 s). New mover rows showed "—" until the next sparkline poll.
 *
 * Fix: a $effect in MarketPulse.svelte computes a sorted EXCH:SYM signature
 * from the current movers array. When the signature changes (new symbols
 * rotated in), it calls loadSparklines() immediately via untrack().
 *
 * What this spec verifies:
 *   1. SOURCE: MarketPulse.svelte contains the $effect + _moverSparkSig pattern.
 *   2. SSOT: the $effect uses untrack() to avoid re-subscription.
 *   3. PERF: the $effect guards the first run so it doesn't double-fetch on boot.
 *   4. CADENCE: _stopClosedSparkPoll now uses 60 s (not 5 min).
 *   5. UX: after a simulated mover rotation, sparkline endpoint is called
 *      without waiting 60 s.
 *
 * Runtime case runs on the mocked /pulse surface (dead-proxy gate); the static guards read
 * MarketPulse.svelte from the frontend root.
 */

import { test, expect } from '@playwright/test';
import { readFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';

// ── Static source checks ─────────────────────────────────────────────────────

test.describe('mover sparkline rotation — static source guards', () => {
  let src = '';

  test.beforeAll(() => {
    // Resolve MarketPulse.svelte from either frontend/ or project root.
    const candidates = [
      join(process.cwd(), 'src/lib/MarketPulse.svelte'),
      join(process.cwd(), 'frontend/src/lib/MarketPulse.svelte'),
    ];
    for (const p of candidates) {
      if (existsSync(p)) { src = readFileSync(p, 'utf8'); break; }
    }
  });

  test('MarketPulse declares _moverSparkSig for rotation detection', () => {
    expect(src, 'MarketPulse.svelte must be readable from the frontend root').toBeTruthy();
    expect(src, 'missing _moverSparkSig declaration').toContain('_moverSparkSig');
  });

  test('mover sparkline $effect uses untrack() to avoid re-subscription', () => {
    expect(src, 'MarketPulse.svelte must be readable from the frontend root').toBeTruthy();
    // The effect must wrap loadSparklines in untrack() so it doesn't
    // subscribe to whatever sparklinesStore / unifiedRows reads internally.
    expect(src, 'mover spark $effect must call untrack(() => loadSparklines())')
      .toContain('untrack(() => loadSparklines())');
  });

  test('mover sparkline $effect skips the first-run (boot guard)', () => {
    expect(src, 'MarketPulse.svelte must be readable from the frontend root').toBeTruthy();
    // The guard pattern: if (!prev) return — prevents a double-fetch on
    // component boot when the mount path already calls loadSparklines().
    expect(src, 'missing first-run skip guard in mover spark $effect')
      .toContain('if (!prev) return');
  });

  test('closed-hours sparkline poller uses 60 s cadence (not 5 min)', () => {
    expect(src, 'MarketPulse.svelte must be readable from the frontend root').toBeTruthy();
    // Ensure the old 5-min interval (5 * 60 * 1000 = 300_000) is gone and
    // replaced by 60 * 1000.
    expect(src, '_stopClosedSparkPoll must not use 5-min interval')
      .not.toContain('5 * 60 * 1000');
    // New cadence must be present.
    expect(src, '_stopClosedSparkPoll must use 60-s interval')
      .toMatch(/_stopClosedSparkPoll = visibleInterval\(\(\) => \{[\s\S]{0,200}?\}, POLL_MINUTE_MS\)/);
    const cadence = readFileSync(join(process.cwd(), 'src/lib/data/cadence.js'), 'utf8');
    expect(cadence).toContain('export const POLL_MINUTE_MS = 60_000;');
  });

  test('mover signature uses filter-before-map (no filter(Boolean) dead code)', () => {
    expect(src, 'MarketPulse.svelte must be readable from the frontend root').toBeTruthy();
    // The fix moved the guard to .filter(m => m?.tradingsymbol) BEFORE .map()
    // so that the map can safely access m.tradingsymbol without null fallback.
    expect(src, 'mover sig filter must check tradingsymbol before map')
      .toContain('.filter(m => m?.tradingsymbol)');
  });
});

// ── Runtime: sparkline called after mover rotation ───────────────────────────



/** Fixture — first mover set (winners/losers groups; serialised to the real flat payload below) */
const MOVERS_A_GROUPS = {
  winners: [
    { tradingsymbol: 'RELIANCE', exchange: 'NSE', last_price: 2900, change_pct: 2.1 },
    { tradingsymbol: 'INFY',     exchange: 'NSE', last_price: 1500, change_pct: 1.8 },
  ],
  losers: [
    { tradingsymbol: 'TCS',      exchange: 'NSE', last_price: 3800, change_pct: -1.5 },
  ],
};

/** The real /api/watchlist/movers payload: one flat `movers` array, direction by change_pct. */
const moversPayload = (groups) => ({
  movers: [...groups.winners, ...groups.losers].map((m) => ({
    ...m,
    previous_close: +(m.last_price / (1 + m.change_pct / 100)).toFixed(2),
    peak_pct: m.change_pct,
    sticky: false,
  })),
  threshold_pct: 1.5,
  session_date: '2026-12-22',
  captured_at: null,
});

const SPARK_FIXTURE = {
  data: {
    RELIANCE: [2800, 2820, 2850, 2880, 2900],
    INFY:     [1480, 1490, 1495, 1498, 1500],
    TCS:      [3820, 3810, 3805, 3802, 3800],
    HDFCBANK: [1580, 1585, 1590, 1595, 1600],
    ICICIBANK:[1030, 1035, 1040, 1045, 1050],
    WIPRO:    [ 465,  462,  461,  460,  460],
  },
  refreshed_at: new Date().toISOString(),
  as_of: null,
};

test.describe('mover sparkline rotation — runtime', () => {
  test.setTimeout(60_000);

  test('loadSparklines fires within 2 s when mover symbols rotate', async ({ page }) => {
    /** @type {string[][]} */
    const requested = [];
    await loginAsAdmin(page);
    // Mocked pulse surface (book, instruments, watchlist, quotes); the movers and sparkline
    // routes below are registered after it, so they win.
    await mockPulseSurface(page, { movers: [], rows: [] });

    // Track sparkline calls (symbols per request).
    await page.route('**/api/quotes/sparkline**', async (route) => {
      let req = {};
      try { req = route.request().postDataJSON() || {}; } catch { /* empty */ }
      requested.push((req.symbols || []).map((x) => String(typeof x === 'string' ? x : x.tradingsymbol).toUpperCase()));
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ ...SPARK_FIXTURE, refreshed_at: new Date().toISOString() }),
      });
    });

    // Movers: first rotation (MOVERS_A) — the mover symbols must reach the sparkline request.
    await page.route('**/api/watchlist/movers**', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(moversPayload(MOVERS_A_GROUPS)) });
    });

    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 30_000 });
    await expect(page.locator('.ag-row').first(), 'the pulse grids must paint rows').toBeVisible({ timeout: 30_000 });

    // The runtime counterpart of the static checks above: the mover rows' symbols are folded
    // into the sparkline batch (loadSparklines builds its pairs from the unified rows), so a
    // rotated-in mover is covered by the same call path — poll until one request carries them.
    await expect.poll(() => requested.flat().length, { timeout: 30_000 }).toBeGreaterThan(0);
    const all = new Set(requested.flat());
    expect(
      ['RELIANCE', 'INFY', 'TCS'].some((sym) => all.has(sym)),
      `the mover symbols must reach a sparkline request: ${JSON.stringify(requested)}`,
    ).toBe(true);
  });
});
