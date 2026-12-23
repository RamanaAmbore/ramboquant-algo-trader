/**
 * pulse_underlying_anchor_sort.spec.js
 *
 * Regression guard for the 2026-10-18 MarketPulse underlying-anchor-row
 * sort fix. Operator-reported ("GOLD at the bottom, should be first") and
 * screenshot-confirmed: `mergeUnderlyingAnchors`'s synthetic underlying row
 * (e.g. "GOLD" shown for a held GOLD option position, even though GOLD
 * itself isn't held) rendered at the BOTTOM of its own underlying's block
 * in the Positions grid instead of leading it.
 *
 * Root cause (confirmed via `pulseGridSetup.test.js`'s unit-level
 * reproduction): the anchor row carries an EMPTY `accounts` Set (it isn't
 * a real position — nothing to add), so `pairGroupSort`'s
 * `${account}|${tier}|${pair_group_key}` key starts directly with the `|`
 * separator (char code 0x7C) once the account segment is empty — which
 * sorts AFTER every real account code (uppercase letters/digits, all
 * < 0x7C). `pairGroupPostSort` (pulseGridSetup.js) now partitions each
 * underlying block into anchor row(s) (always first) and everything else
 * (sorted via the existing `pairGroupSort`), instead of running the whole
 * block through one key-based sort where the anchor's missing account
 * always loses.
 *
 * Also covers the label fix: the anchor row shows the virtual-root label
 * ("GOLD") via the shared `formatPositionSymbol()` (rootOf.js) — the SAME
 * function the derivatives Legs grid's own underlying-anchor row now
 * calls (see derivatives_legs_underlying_anchor.spec.js), not the raw
 * dated contract.
 *
 * Fixture pattern: /api/positions/ and /api/instruments/ are fully mocked
 * (date-relative GOLD futures + same-month CE/PE) — see buildFixture().
 *
 * Run:
 *   npx playwright test e2e/pulse_underlying_anchor_sort.spec.js --project=chromium-desktop
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 20_000;
const ACCT = 'ZG0790';

// Hermetic fixture (2026-12-23): the instruments master is MOCKED relative to
// "today" instead of read from the live API. Reading the live master made the
// spec date-dependent: its "front-month" pick (earliest listed GOLD future)
// could be a contract that has already expired (isMcxFutureStillCurrent ==
// false), which legitimately falls out of the virtual-root slot map and
// renders as the raw dated contract ("GOLD-05DEC26-FUT") — the documented
// far-month pass-through, not the anchor-label behaviour under test. Here the
// two listed futures are always the next two future months, so the first is
// the real current front month and the anchor label must be the bare root.
let GOLD_ROWS = [];
let INSTRUMENTS = [];

const _MON = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];

function buildFixture() {
  const now = new Date();
  const mk = (offset) => {
    const d = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + offset, 1));
    const yy = String(d.getUTCFullYear()).slice(2);
    const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
    return { yy, mon: _MON[d.getUTCMonth()], x: `${d.getUTCFullYear()}-${mm}-25` };
  };
  const m1 = mk(1);
  const m2 = mk(2);
  const fut = (m) => ({ s: `GOLD${m.yy}${m.mon}FUT`, e: 'MCX', t: 'FUT', u: 'GOLD', x: m.x, ls: 1, ts: 1, k: 0 });
  const opt = (t, k) => ({ s: `GOLD${m1.yy}${m1.mon}${k}${t}`, e: 'MCX', t, u: 'GOLD', x: m1.x, ls: 1, ts: 1, k });
  const ce = opt('CE', 120000);
  const pe = opt('PE', 118000);
  INSTRUMENTS = [fut(m1), fut(m2), ce, pe];
  GOLD_ROWS = [
    {
      tradingsymbol: ce.s, symbol: ce.s, exchange: 'MCX',
      account: ACCT, product: 'NRML', quantity: 100, average_price: ce.k * 0.02, last_price: ce.k * 0.015,
      pnl: -30600, realised: 0, unrealised: -30600, day_pnl: -30600, prev_settlement_pnl: 0,
      close_price: ce.k * 0.02, lot_size: ce.ls,
    },
    {
      tradingsymbol: pe.s, symbol: pe.s, exchange: 'MCX',
      account: ACCT, product: 'NRML', quantity: -100, average_price: pe.k * 0.005, last_price: pe.k * 0.004,
      pnl: 8650, realised: 0, unrealised: 8650, day_pnl: 8650, prev_settlement_pnl: 0,
      close_price: pe.k * 0.005, lot_size: pe.ls,
    },
  ];
}

const POSITIONS_RE = /\/api\/positions\/(\?.*)?$/;

async function mockPositions(/** @type {import('@playwright/test').Page} */ page) {
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: new Date().toISOString().slice(0, 10), count: INSTRUMENTS.length, items: INSTRUMENTS }),
  }));
  await page.route(POSITIONS_RE, async (route) => {
    if (route.request().method() !== 'GET') { await route.continue(); return; }
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: GOLD_ROWS, summary: [], refreshed_at: new Date().toISOString(), source: 'live', as_of: null }),
    });
  });
}

test.beforeAll(() => { buildFixture(); });

test.beforeEach(async ({ page }) => {
  await loginAsAdmin(page);
  await mockPositions(page);
});

/**
 * Resolve the GOLD rows inside the Positions bucket grid specifically
 * (scoped to `.mp-bucket-positions` — the page's WATCHLIST card also
 * pins a bare "GOLD" row, which an unscoped `:has-text("GOLD")` locator
 * would match first and silently test the wrong grid entirely), ordered
 * by their actual VISUAL top position rather than DOM/locator order —
 * ag-Grid is virtualized and reuses/repositions row elements via
 * `transform`, so DOM order does not reliably track visual row order
 * after a sort. Waits for the instruments-cache-driven symbol-label
 * re-render (MarketPulse.svelte's `_pulseSymFmtCache.clear()` on
 * `instrumentsCacheVersion` change) before measuring.
 *
 * @param {import('@playwright/test').Page} page
 * @returns {Promise<import('@playwright/test').Locator[]>} rows, top-to-bottom
 */
async function goldRowsTopToBottom(page) {
  const goldRows = page.locator('.mp-bucket-positions .ag-row:has-text("GOLD")');
  await expect(goldRows.first()).toBeVisible({ timeout: TIMEOUT });
  // Poll for the anchor row specifically (not just "a GOLD row") — the
  // underlying-quote batchQuote fetch + mergeUnderlyingAnchors re-render
  // that produces it can land well after the first real leg row paints.
  await expect(async () => {
    expect(await goldRows.count()).toBeGreaterThanOrEqual(3);
  }).toPass({ timeout: TIMEOUT });

  const count = await goldRows.count();
  const withY = await Promise.all(
    Array.from({ length: count }, async (_, i) => {
      const loc = goldRows.nth(i);
      const box = await loc.boundingBox();
      return { loc, y: box?.y ?? Number.MAX_SAFE_INTEGER };
    })
  );
  withY.sort((a, b) => a.y - b.y);
  return withY.map((r) => r.loc);
}

test.describe('MarketPulse Positions grid — underlying-anchor row sort + label', () => {
  test('the GOLD underlying-anchor row renders FIRST within its block, ahead of its own CE legs', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const rows = await goldRowsTopToBottom(page);
    expect(rows.length).toBeGreaterThanOrEqual(3); // 1 anchor + 2 real CE/PE legs

    const texts = await Promise.all(rows.map((r) => r.textContent()));
    // The anchor's own symbol label is bare "GOLD" (virtual root) — a real
    // CE/PE leg's symbol always carries a strike digit right after "GOLD"
    // (e.g. "GOLD26DEC119000CE"), so "GOLD" NOT immediately followed by a
    // digit distinguishes the anchor from every real leg without needing
    // a specific CSS hook.
    expect(texts[0]).toMatch(/GOLD(?!\d)/);
    for (const t of texts.slice(1)) {
      expect(t).not.toBe(texts[0]);
    }
  });

  test('the anchor row label is the virtual root "GOLD", not a dated contract', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const rows = await goldRowsTopToBottom(page);
    const firstRowText = (await rows[0].textContent()) || '';
    // Must not contain a dated-contract suffix — those belong to the
    // resolved tradingsymbol, not the virtual-root display label.
    expect(firstRowText).not.toMatch(/FUT|\d{2}[A-Z]{3}/);
  });

  test('the anchor row\'s St column shows "X" (2026-10-18, operator: "make st as x, with similar coding like o")', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const rows = await goldRowsTopToBottom(page);

    const stBtn = rows[0].locator('.pos-state-badge-btn');
    await expect(stBtn).toHaveCount(1);
    await expect(stBtn).toHaveAttribute('data-pos-state', 'anchor');
    await expect(stBtn).toHaveText('X');
  });

  test('the anchor row\'s symbol cell has a gray right-edge bar, like other rows\' colored bar', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const rows = await goldRowsTopToBottom(page);

    const symCell = rows[0].locator('.ag-col-sym, .ag-col-sym-left').first();
    await expect(symCell).toHaveClass(/sym-anchor-bar/);
    // A real leg row (second GOLD row onward) carries chg-up/chg-down
    // instead — never sym-anchor-bar.
    const realSymCell = rows[1].locator('.ag-col-sym, .ag-col-sym-left').first();
    const realCls = (await realSymCell.getAttribute('class')) || '';
    expect(realCls).not.toMatch(/sym-anchor-bar/);
  });
});
