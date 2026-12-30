/**
 * pnl_positions_closed_hours_ssot.spec.js
 *
 * Closed-hours Day P&L for positions, after the 2026-08 / 2026-12-16 fixes.
 *
 * Current contract:
 *  - Backend (backend/api/routes/positions_helpers.py): the snapshot row's
 *    close basis is `actual_previous_close` — the frozen prior-session
 *    settlement price, read from daily_book.prev_close and guarded to be
 *    > 0 (None otherwise). It is passed to the row builder as
 *    `previous_close`, and the snapshot day P&L is computed from it by
 *    `_compute_snapshot_day_pnl`. The carried-row baseline is re-derived
 *    from that same settlement-anchored figure (2026-12-16 cross-session fix).
 *  - Frontend (frontend/src/lib/data/pulseUnified.js mergePositionRows): the
 *    day P&L is `selectPosition(r)` (bookRows.js), i.e. the SSOT
 *    `baseDayPnlForPosition(r)` per row. It does not call
 *    livePositionDayPnl and carries no isMarketOpen() / _mktOpen gate, so a
 *    closed-hours snapshot is never zeroed by a live-LTP recompute.
 *
 * Scenarios:
 *  1. Static pin: positions_helpers.py derives actual_previous_close from the
 *     settlement previous_close (guarded) and passes it to the row builder.
 *  2. Static pin: the snapshot day P&L is computed from actual_previous_close.
 *  3. Rendered: a closed-hours snapshot (market closed, source 'snapshot')
 *     shows the carried row's baseline-diff Day P&L in the NavStrip P Market
 *     slot (5000 − 3000 = ₹2K), not ~0 from a live recompute.
 *  4. Static pin: mergePositionRows uses baseDayPnlForPosition and has no
 *     live-LTP helper or market-open gate.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { readFileSync } from 'fs';

// Repo-relative source paths: the worktree (or CI clone) is wherever the suite runs.
const ROW_BUILDER = new URL('../../backend/api/routes/positions_snapshot_rows.py', import.meta.url);
const FRONTEND_DATA = new URL('../src/lib/data/', import.meta.url);

test.setTimeout(60_000);

const TIMEOUT = 20_000;

test.describe('Positions day P&L closed-hours SSOT', () => {
  test('1-SSOT: backend derives actual_previous_close from settlement previous_close and passes it to the row builder', () => {
    const source = readFileSync(ROW_BUILDER, 'utf-8');
    expect(source, 'actual_previous_close must be defined').toContain('actual_previous_close = ');
    // Guarded: only a strictly positive settlement price becomes the close basis.
    expect(source).toMatch(/actual_previous_close = float\(_pc_raw\) if _pc_raw and float\(_pc_raw\) > 0 else None/);
    // Passed to the row builder as previous_close.
    expect(source).toMatch(/previous_close=actual_previous_close,/);
  });

  test('2-Stale: snapshot day P&L is computed from actual_previous_close, not a raw prev_ltp', () => {
    const source = readFileSync(ROW_BUILDER, 'utf-8');
    expect(source).toContain('computed_day_pnl = _compute_snapshot_day_pnl(actual_previous_close, _total, _avg, _oq, day_pnl)');
    // The carried-row baseline is re-derived from the same settlement-anchored figure.
    expect(source).toContain('prev_pnl_val = _total - float(computed_day_pnl)');
    expect(source).not.toMatch(/computed_day_pnl\s*=\s*_compute_snapshot_day_pnl\([^)]*prev_ltp/);
  });

  test('3-UX: closed-hours snapshot shows the carried baseline-diff Day P&L in the NavStrip P Market slot', async ({ page }) => {
    await loginAsAdmin(page);
    await page.route('**/api/market/status', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ nse_open: false, mcx_open: false, any_open: false, is_holiday: false }),
      })
    );
    await page.route('**/api/positions**', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          rows: [{
            account: 'ZG0790', tradingsymbol: 'NIFTY26JAN25000CE', exchange: 'NFO', product: 'NRML',
            quantity: 50, overnight_quantity: 50, average_price: 180.5, last_price: 210.25,
            close_price: 190, prev_close: 190, realised: 0, unrealised: 5000, pnl: 5000,
            prev_settlement_pnl: 3000, day_change_val: 2000, day_change_percentage: 5.4, instrument_token: 1,
          }],
          summary: [],
          refreshed_at: 'closed-hours-fixture',
          as_of: '2026-12-15T10:00:00+05:30',
          stale_accounts: [],
          source: 'snapshot',
        }),
      })
    );
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const strip = page.locator('.ps-strip').first();
    await expect(strip).toBeVisible({ timeout: TIMEOUT });
    const marketSlot = strip.locator('.ps-agg').first().locator('.ps-agg-v').nth(0);
    await expect(marketSlot).toHaveText(/^₹?2K$/, { timeout: TIMEOUT });
  });

  test('4-SSOT: mergePositionRows in pulseUnified.js uses baseDayPnlForPosition and has no live-LTP or market-open gate', () => {
    const source = readFileSync(new URL('pulseUnified.js', FRONTEND_DATA), 'utf-8');
    expect(source, 'pulseUnified.js must not call livePositionDayPnl').not.toContain('livePositionDayPnl(');
    const mergeStart = source.indexOf('export function mergePositionRows');
    expect(mergeStart, 'mergePositionRows must be defined in pulseUnified.js').toBeGreaterThan(-1);
    const mergeEnd = source.indexOf('export function mergeHoldingRows', mergeStart);
    const mergeBody = mergeEnd > -1 ? source.slice(mergeStart, mergeEnd) : source.slice(mergeStart, mergeStart + 2000);
    // #187: the figure comes from the book selector, which applies the formula to the raw row.
    expect(mergeBody).toContain('const sel = selectPosition(r, ');
    expect(mergeBody, 'mergePositionRows day P&L must be the selector figure').toContain('row.day_pnl = (row.day_pnl ?? 0) + sel._day_pnl;');
    const book = readFileSync(new URL('bookRows.js', FRONTEND_DATA), 'utf-8');
    expect(book).toContain('const day = baseDayPnlForPosition(r);');
    // A closed exchange takes no tick, so a closed-hours snapshot stays frozen.
    expect(book).toContain('segmentOpenForExchange(');
    expect(mergeBody, 'mergePositionRows must not call isMarketOpen()').not.toContain('isMarketOpen()');
    expect(mergeBody, 'mergePositionRows must not use _mktOpen').not.toContain('_mktOpen');
  });
});
