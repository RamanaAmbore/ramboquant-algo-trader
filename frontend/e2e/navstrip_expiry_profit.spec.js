/**
 * NavStrip P pill — three slash-joined values including expiry profit.
 *
 * Verifies (five quality dimensions per feedback_test_dimensions.md):
 *   SSOT     — same structure rendered on both /pulse and /dashboard
 *   Perf     — P pill renders without extra broker round-trip (no /api/auth/firm-nav
 *              request triggered by the expiry value)
 *   Stale    — no stale pattern: ps-exp class present, amber color token
 *   Reuse    — ps-agg component pattern reused, no inline style hacks
 *   UX       — numeric value formatted consistently (aggCompact, tabular-nums),
 *              expiry value is amber (#fbbf24), pill fits on mobile viewport
 *
 * Determinism: the book, market status, instruments and quote batch are all
 * mocked (fixtures/pulseEnv.js), so the expected slot sums are constants and
 * the suite passes at any wall-clock hour. Waits are explicit element / response
 * waits — no fixed sleeps, no networkidle.
 *
 * Run:
 *   cd frontend && npx playwright test navstrip_expiry_profit --workers=2
 */

import { test, expect } from '@playwright/test';
import { pinMarketHours } from './fixtures/marketClock.js';
import { loginAsAdmin } from './fixtures/auth.js';
import { PULSE_BOOK, PULSE_ALL_DAY_TOTAL, PULSE_ALL_PNL_TOTAL } from './fixtures/pulseEnv.js';
import { mockGroupCBookEnv } from './fixtures/groupC_strictEnv.js';

const TIMEOUT = 20_000;

/** Parse a compact money string (1.2K / 3.45L / 1.2C / plain) into a number. */
function parseAggCompact(raw) {
  const s = String(raw || '').replace(/[₹,\s]/g, '');
  if (!s || s === '0') return 0;
  if (s.endsWith('C')) return parseFloat(s) * 10_000_000;
  if (s.endsWith('L')) return parseFloat(s) * 100_000;
  if (s.endsWith('K')) return parseFloat(s) * 1_000;
  return parseFloat(s) || 0;
}

/** Format a fixture total the way aggCompact renders 1K..99K (whole thousands). */
function fmtK(v) {
  return `${Math.round(v / 1000)}K`;
}

/** Wait until the strip's first poll has landed (P pill slot 1 renders a non-blank value). */
async function waitForStripSettled(strip) {
  const today = strip.locator('.ps-agg').first().locator('.ps-agg-v').nth(0);
  await expect(today).not.toBeEmpty({ timeout: TIMEOUT });
  return today;
}

// ── SSOT: same structure on /pulse and /dashboard ─────────────────────────

test.describe('P pill — three values present', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await pinMarketHours(page);
    await mockGroupCBookEnv(page);
  });

  /**
   * The P pill (.ps-agg:first-child) must contain exactly:
   *   [label "P"] [value today] [sep "/"] [value adjusted-market-change]
   *   [sep "/"] [value lifetime] [sep "/"] [value expiry]
   * i.e. 3 separators and 4 .ps-agg-v spans. (2026-12: "Adjusted Market
   * Change" — a model-derived stub, .ps-model — inserted as the 2nd value.)
   */
  async function assertPPillFourValues(page, route) {
    await page.goto(route, { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });

    const pPill = strip.locator('.ps-agg').first();
    await expect(pPill).toBeVisible({ timeout: TIMEOUT });

    const vals = pPill.locator('.ps-agg-v');
    await expect(vals).toHaveCount(4, { timeout: TIMEOUT });
    await expect(pPill.locator('.ps-agg-sep')).toHaveCount(3, { timeout: TIMEOUT });
    await expect(pPill.locator('.ps-agg-k')).toHaveText('P');
    await expect(vals.nth(1)).toHaveClass(/ps-model/);
    await expect(vals.nth(3)).toHaveClass(/ps-exp/);

    for (let i = 0; i < 4; i++) {
      await expect(vals.nth(i)).not.toBeEmpty();
    }
  }

  test('/pulse — P pill has four slash-joined values', async ({ page }) => {
    await assertPPillFourValues(page, '/pulse');
  });

  test('/dashboard — P pill has four slash-joined values', async ({ page }) => {
    // /dashboard is the operator algo page that carries the ps-strip.
    await assertPPillFourValues(page, '/dashboard');
  });
});

// ── Perf: no extra broker API call caused by expiry computation ───────────

test.describe('Perf — no extra broker API call', () => {
  test('expiry profit value computed client-side (no /firm-nav XHR on /pulse)', async ({ page }) => {
    await loginAsAdmin(page);
    const firmNavCalls = [];
    await pinMarketHours(page);
    await mockGroupCBookEnv(page, { onFirmNav: () => firmNavCalls.push(1) });

    const positionsLoaded = page.waitForResponse((r) => r.url().includes('/api/positions'));
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    await positionsLoaded;
    await waitForStripSettled(strip);

    // /pulse does NOT call /auth/firm-nav — the expiry profit is computed
    // client-side from positionsStore data already fetched by the strip.
    expect(firmNavCalls.length).toBe(0);
  });
});

// ── UX: ps-exp class resolves to amber, tabular-nums ──────────────────────

test.describe('UX — amber color and tabular-nums', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await pinMarketHours(page);
    await mockGroupCBookEnv(page);
  });

  test('ps-exp class resolves to amber color token', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });

    const expiryVal = strip.locator('.ps-agg').first().locator('.ps-exp').first();
    await expect(expiryVal).toBeVisible({ timeout: TIMEOUT });
    await expect(expiryVal).toHaveClass(/ps-exp/);

    const color = await expiryVal.evaluate((el) => getComputedStyle(el).color);
    expect(color === 'rgb(251, 191, 36)', `expected amber #fbbf24, got ${color}`).toBe(true);
  });

  test('expiry value uses tabular-nums', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });

    const expiryVal = strip.locator('.ps-agg').first().locator('.ps-exp').first();
    await expect(expiryVal).toBeVisible({ timeout: TIMEOUT });
    const fontVariant = await expiryVal.evaluate((el) => getComputedStyle(el).fontVariantNumeric);
    expect(fontVariant).toContain('tabular-nums');
  });
});

// ── SSOT: root+strike derived via decomposeSymbol, not instruments cache ──
//
// Regression guard for the instruments-cache-cold bug: when the instruments
// cache hasn't loaded yet, getInstrument(sym)?.u returns undefined → every
// option leg is skipped → _expiryProfit = 0. The fix uses decomposeSymbol
// (pure regex) as the primary path.

test.describe('SSOT — decomposeSymbol used for root+strike (cache-independent)', () => {
  test('decomposeSymbol extracts root+strike from canonical NFO option symbols', async ({ page }) => {
    // Pure parse guard: the same regexes the fix uses, run in the browser context.
    const results = await page.evaluate(() => {
      const cases = [
        'NIFTY26JUN22000CE',
        'BANKNIFTY26JUN50000PE',
        'NIFTY2542422000CE',    // weekly
        'CRUDEOIL26JUN8500PE',  // MCX
      ];
      return cases.map((sym) => {
        const monthly = /^([A-Z]+?)(\d{2})([A-Z]{3})(\d+(?:\.\d+)?)(CE|PE)$/i.exec(sym);
        const weekly = /^([A-Z]+?)(\d{2})([1-9OND])(\d{2})(\d+(?:\.\d+)?)(CE|PE)$/i.exec(sym);
        if (monthly) return { sym, root: monthly[1], strike: Number(monthly[4]), ok: true };
        if (weekly) return { sym, root: weekly[1], strike: Number(weekly[5]), ok: true };
        return { sym, root: null, strike: null, ok: false };
      });
    });

    for (const r of results) {
      expect(r.ok, `decomposeSymbol parse failed for ${r.sym}`).toBe(true);
      expect(r.root, `no root for ${r.sym}`).toBeTruthy();
      expect(r.strike, `no strike for ${r.sym}`).toBeGreaterThan(0);
    }
  });

  test('expiry pill value is non-zero after spot poll when F&O positions exist', async ({ page }) => {
    await loginAsAdmin(page);
    const batchKeys = [];
    await pinMarketHours(page);
    await mockGroupCBookEnv(page, { onBatch: (keys) => batchKeys.push(...keys) });

    const batchDone = page.waitForResponse((r) => r.url().includes('/api/quote/batch'));
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    await batchDone;

    // The book has F&O positions (NFO option + future, MCX option): the spot
    // batch must have been requested and the expiry pill must render non-zero.
    expect(batchKeys.length, 'expected batchQuote call for underlying spots').toBeGreaterThan(0);
    const expiryVal = strip.locator('.ps-agg').first().locator('.ps-exp').first();
    await expect(expiryVal).not.toHaveText('0', { timeout: TIMEOUT });
  });
});

// ── P pill slots 1 + 2 — F&O-filtered SSOT ────────────────────────────────
//
// Slot 1 = today's F&O-only day P&L (excludes equity).
// Slot 2 = lifetime F&O-only cumulative P&L (uses p.pnl).
// Expected sums come from the fixed PULSE_BOOK constants.

test.describe('P pill slots 1 + 2 — F&O-filtered SSOT', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await pinMarketHours(page);
    await mockGroupCBookEnv(page);
  });

  test('/pulse — slot 1 (today) is non-empty string', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    const todayVal = await waitForStripSettled(strip);
    expect((await todayVal.textContent())?.trim(), 'slot 1 must not be blank').toBeTruthy();
  });

  test('/pulse — slot 2 (lifetime) is non-empty string', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    await waitForStripSettled(strip);
    // index 1 is the 2026-12 theo stub; index 2 is lifetime
    const lifetimeVal = strip.locator('.ps-agg').first().locator('.ps-agg-v').nth(2);
    await expect(lifetimeVal).not.toBeEmpty({ timeout: TIMEOUT });
  });

  test('/pulse — slot 1 equals the whole-book dayTotal (SSOT, no exchange filter)', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    const todayVal = await waitForStripSettled(strip);
    // Fixture day P&L is exact: 6000 across all four rows -> "6K".
    await expect(todayVal).toHaveText(`₹${fmtK(PULSE_ALL_DAY_TOTAL)}`, { timeout: TIMEOUT });
  });

  test('/pulse — slot 2 equals the whole-book lifetime pnlTotal (SSOT)', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    await waitForStripSettled(strip);
    // index 2 is lifetime; fixture pnl sums to 24000 -> "24K".
    const lifetimeVal = strip.locator('.ps-agg').first().locator('.ps-agg-v').nth(2);
    await expect(lifetimeVal).toHaveText(`₹${fmtK(PULSE_ALL_PNL_TOTAL)}`, { timeout: TIMEOUT });
  });

  test('/dashboard — P pill slot structure identical to /pulse', async ({ page }) => {
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    await waitForStripSettled(strip);

    const vals = strip.locator('.ps-agg').first().locator('.ps-agg-v');
    await expect(vals).toHaveCount(4, { timeout: TIMEOUT });
    for (const i of [0, 2]) {
      await expect(vals.nth(i), `slot at index ${i} must not be blank on /dashboard`).not.toBeEmpty();
    }
    await expect(vals.nth(3)).toHaveClass(/ps-exp/);
  });
});

// ── Slot 3 regression guard: MCX options must be counted after instruments ─
//
// Root cause (2026-07-01): onMount called _load() before loadInstruments()
// resolved → findNearestFuture("CRUDEOIL") null → MCX options skipped. Fix:
// re-run _loadUnderlyingSpots() once instruments resolve. Guard: the spot batch
// is requested for the MCX underlying, and the expiry pill is populated.

test.describe('Slot 3 — MCX options counted after instruments load', () => {
  test('slot 3 resolves the MCX underlying after instruments warm (MCX coverage regression guard)', async ({ page }) => {
    await loginAsAdmin(page);
    // One entry per batchQuote call, so "after" means "a later request".
    const batches = [];
    await pinMarketHours(page);
    await mockGroupCBookEnv(page, { onBatch: (keys) => batches.push(keys) });

    const batchDone = page.waitForResponse((r) => r.url().includes('/api/quote/batch'));
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    await batchDone;

    // Positive pin: the MCX underlying resolves to the real CRUDEOIL future,
    // so its spot is requested. This is what keeps the check below from
    // passing vacuously.
    const hasReal = (b) => b.includes('MCX:CRUDEOIL26DECFUT');
    await expect.poll(() => batches.some(hasReal), { timeout: TIMEOUT }).toBe(true);

    // Negative pin, scoped to after the real future resolved. The synthetic
    // MCX:CRUDEOIL stub is deliberately sent on the cold first pass, before
    // the instrument index exists: base PositionStrip.svelte documents that
    // fallback (its onMount comment: the cold-cache first load falls back to
    // synthetic "MCX:CRUDEOIL" keys, then _loadUnderlyingSpots() re-runs once
    // instruments resolve). Test added in e54c2d92d. Once the real future is
    // resolved, no later batch may carry the stub.
    const firstReal = batches.findIndex(hasReal);
    const stubAfterReal = batches.slice(firstReal + 1).some((b) => b.includes('MCX:CRUDEOIL'));
    expect(stubAfterReal, 'stub key must be absent from every spot batch sent after the real future resolved').toBe(false);
    const expirySpan = strip.locator('.ps-agg').first().locator('.ps-exp').first();
    await expect(expirySpan).not.toBeEmpty({ timeout: TIMEOUT });
  });
});

test.describe('Slot 3 — per-row F&O contribution diagnostic (mocked book)', () => {
  test('expiry pill renders for the fixture F&O legs and the book has the expected F&O row count', async ({ page }) => {
    await loginAsAdmin(page);
    await pinMarketHours(page);
    await mockGroupCBookEnv(page);
    const positionsDone = page.waitForResponse((r) => r.url().includes('/api/positions'));
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    await positionsDone;
    await waitForStripSettled(strip);

    // Fixture: 3 F&O legs (NFO CE, NFO FUT, MCX PE) + 1 equity row.
    expect(PULSE_BOOK.filter((r) => r.exchange !== 'NSE').length).toBe(3);
    const expiryVal = strip.locator('.ps-agg').first().locator('.ps-exp').first();
    await expect(expiryVal).toBeVisible({ timeout: TIMEOUT });
    await expect(expiryVal).not.toHaveText('0');
  });
});

// ── Slot 1 — NavStrip P slot 1 matches the Pulse Positions TOTAL Day P&L ─

test.describe('Slot 1 — NavStrip P slot 1 matches the Pulse Positions TOTAL Day P&L (one SSOT)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await pinMarketHours(page);
    await mockGroupCBookEnv(page);
  });

  test('slot 1 rendered value matches the Positions grid TOTAL Day P&L within rounding', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });

    function parseMoney(s) {
      const t = String(s || '').replace(/[₹$,\s]/g, '');
      if (!t || t === '—') return null;
      const m = t.match(/^([+-]?[\d.]+)([CLK])?$/);
      if (!m) return null;
      const mult = { C: 10_000_000, L: 100_000, K: 1_000 }[m[2]] ?? 1;
      return parseFloat(m[1]) * mult;
    }

    const todayVal = await waitForStripSettled(strip);
    const totalCell = page.locator('[row-id="__total_positions"] [col-id="day_pnl"]').first();
    await expect.poll(async () => parseMoney(await totalCell.textContent().catch(() => null)), { timeout: 30_000 }).not.toBeNull();

    const rendered = parseMoney(await todayVal.textContent());
    const gridTotal = parseMoney(await totalCell.textContent());
    const tol = Math.max(1_000, Math.abs(gridTotal) * 0.02);
    expect(
      Math.abs(rendered - gridTotal),
      `slot 1 "${await todayVal.textContent()}" (${rendered}) must equal the Positions TOTAL Day P&L (${gridTotal})`
    ).toBeLessThanOrEqual(tol);
  });
});

// ── Mobile: P pill fits within viewport width on 360px phone ─────────────

test.describe('Mobile layout — P pill fits', () => {
  test.use({ viewport: { width: 360, height: 800 } });

  test('three pills and P pill fit within 360px viewport', async ({ page }) => {
    await loginAsAdmin(page);
    await pinMarketHours(page);
    await mockGroupCBookEnv(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    await waitForStripSettled(strip);

    const stripBox = await strip.boundingBox();
    expect(stripBox).toBeTruthy();
    const pills = strip.locator('.ps-agg');
    await expect(pills).toHaveCount(3, { timeout: TIMEOUT });

    for (const pill of await pills.all()) {
      const box = await pill.boundingBox();
      expect(box, 'pill must have a layout box').toBeTruthy();
      expect(box.x + box.width).toBeLessThanOrEqual(stripBox.x + stripBox.width + 8);
    }
  });
});

test.describe('Slot 1 — market-open transition reloads the book at once', () => {
  test('clock says closed, status says open: P slot 1 fills without waiting for the next poll', async ({ page }) => {
    await loginAsAdmin(page);
    await mockGroupCBookEnv(page);
    // Book poller at 60s: only the transition's own reload can fill the slot in time.
    await page.route('**/api/settings/polling**', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify([{ key: 'polling.book_live_ms', value: 60000 }]),
    }));
    const night = new Date(Date.now() + 5.5 * 3600_000); // IST wall clock in UTC fields
    while (night.getUTCDay() === 0 || night.getUTCDay() === 6) night.setUTCDate(night.getUTCDate() - 1);
    night.setUTCHours(-4, -30, 0, 0); // 02:00 IST of that weekday
    await page.clock.install({ time: night });
    const booked = page.waitForResponse((r) => r.url().includes('/api/positions/'));
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    const slot = page.locator('.ps-agg').filter({ has: page.locator('.ps-agg-k.ps-k-p') }).locator('.ps-agg-v').first();
    await booked;
    // Without the transition reload the next book poll is at least 5s away.
    await expect(slot).toHaveText(/6K/, { timeout: 3_000 });
  });
});
