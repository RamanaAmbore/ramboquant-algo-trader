// Regression guard: MCX mover rows must carry a `quote_symbol` field
// (e.g. "CRUDEOIL26JUNFUT") so the LTP column's _liveLtpSnap lookup
// hits the same symbolStore key that SSE ticks write to. Before this
// fix, MCX mover rows had `tradingsymbol="CRUDEOIL"` (bare root) while
// SSE was keyed on the resolved contract — causing LTP cells to fall
// back to the 30 s polled last_price instead of the sub-second SSE tick.
//
// Five quality dimensions:
//   1. SSOT       — mkResolveCellLtp in pulseColumns.js tries quote_symbol
//                   before tradingsymbol; single resolution point.
//   2. Performance — Assertions are post-render, no polling loops.
//   3. Stale code — Grep confirms mkResolveCellLtp checks quote_symbol.
//                   Grep confirms _publishMoverRows writes both quote_symbol
//                   and tradingsymbol keys to symbolStore.
//   4. Reusable   — Uses page.route mock for /api/watchlist/movers.
//   5. UX         — MCX mover row LTP resolves from the quote_symbol slot;
//                   no fallback to stale polled value.

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

test.setTimeout(60_000);

async function signIn(page) {
  await loginAsAdmin(page);
}

// STALE CODE check — mkResolveCellLtp must probe quote_symbol.
test('pulseColumns.js: mkResolveCellLtp probes quote_symbol before tradingsymbol', async () => {
  const { readFileSync } = await import('fs');
  const src = readFileSync('src/lib/data/pulseColumns.js', 'utf8');
  const idx = src.indexOf('export function mkResolveCellLtp');
  expect(idx).toBeGreaterThan(0);
  const fnEnd = src.indexOf('\n}', idx);
  const fn = src.slice(idx, fnEnd + 2);
  expect(fn).toContain('quote_symbol');
  // The p.data.quote_symbol code line must appear before the
  // p.data.tradingsymbol code line (comments may mention either in any order).
  const qsCodeIdx = fn.indexOf('p.data.quote_symbol');
  const tsCodeIdx = fn.indexOf('p.data.tradingsymbol');
  expect(qsCodeIdx).toBeGreaterThan(0);
  expect(tsCodeIdx).toBeGreaterThan(0);
  expect(qsCodeIdx).toBeLessThan(tsCodeIdx);
});

// STALE CODE check — _publishMoverRows must write quote_symbol key.
test('marketDataStores.svelte.js: _publishMoverRows writes quote_symbol to symbolStore', async () => {
  const { readFileSync } = await import('fs');
  const src = readFileSync('src/lib/data/marketDataStores.svelte.js', 'utf8');
  const idx = src.indexOf('function _publishMoverRows');
  expect(idx).toBeGreaterThan(0);
  const fnEnd = src.indexOf('\n}', idx);
  const fn = src.slice(idx, fnEnd + 2);
  expect(fn).toContain('quote_symbol');
  // Both quote_symbol and tradingsymbol keys must be added to the batch.
  expect(fn).toContain('sym: quoteSym');
  expect(fn).toContain('sym, fields');
});

// STALE CODE check — MoverRow fetcher copies quote_symbol onto row.
test('marketDataStores.svelte.js: moversStore fetcher copies quote_symbol', async () => {
  const { readFileSync } = await import('fs');
  const src = readFileSync('src/lib/data/marketDataStores.svelte.js', 'utf8');
  // Find the moversStore rows.push block.
  const idx = src.indexOf("rows.push({");
  expect(idx).toBeGreaterThan(0);
  const pushBlock = src.slice(idx, src.indexOf('});', idx) + 3);
  expect(pushBlock).toContain('quote_symbol');
});

// Integration test: MCX mover row with quote_symbol has LTP populated from
// the quote_symbol slot in symbolStore via mkResolveCellLtp.
test('MCX mover row: LTP uses quote_symbol slot from symbolStore', async ({ page }) => {
  await signIn(page);

  const MOVER_QUOTE_SYM = 'CRUDEOIL26JUNFUT';
  const MOVER_BARE_SYM  = 'CRUDEOIL';
  const LIVE_LTP        = 7234.5;

  // Inject a mover row with a bare MCX root + resolved quote_symbol.
  await page.route('**/api/watchlist/movers**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        movers: [{
          tradingsymbol: MOVER_BARE_SYM,
          exchange: 'MCX',
          last_price: 7100,          // polled value — should be superseded
          previous_close: 7050,
          change_pct: 0.71,
          peak_pct: 0.71,
          sticky: false,
          price_source: 'live',
          is_animating: true,
          quote_symbol: MOVER_QUOTE_SYM,
        }],
        threshold_pct: 0.5,
        session_date: '2026-07-03',
        captured_at: null,
      }),
    });
  });

  await mockMarketStatus(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 40_000 });
  await page.waitForFunction(() => !!window.__stores?.mergeSymbolUpdate, null, { timeout: 30_000 });

  // The mover row for the bare root must render (movers store row shape).
  const moverRow = page.locator('.ag-row[row-id^="CRUDEOIL"]').filter({ has: page.locator('[col-id="ltp"]') }).first();
  await expect(moverRow).toBeAttached({ timeout: 30_000 });

  // Write the live LTP under the RESOLVED CONTRACT key — what SSE ticks do.
  // The LTP cell must read it via quote_symbol, not the polled 7100 value.
  await page.evaluate(({ sym, ltp }) => {
    window.__stores.mergeSymbolUpdate(sym, { ltp }, { ltp_ts: Date.now() });
  }, { sym: MOVER_QUOTE_SYM, ltp: LIVE_LTP });

  await expect.poll(async () => {
    const txt = await page.locator('.ag-row[row-id^="CRUDEOIL"] [col-id="ltp"]').first().textContent();
    return (txt || '').replace(/[,\s₹]/g, '');
  }, { timeout: 10_000, message: 'MCX mover LTP must come from the quote_symbol (contract) slot' }).toBe('7234.50');
});
