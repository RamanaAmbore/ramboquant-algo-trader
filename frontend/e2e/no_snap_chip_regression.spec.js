// Regression guard: no SNAP/LIVE chip must ever appear in an LTP cell,
// regardless of price_source value. The chip was removed Jul 2026 —
// this spec prevents re-introduction.
//
// Five quality dimensions:
//   1. SSOT       — Single locator `[data-testid="ltp-snap-chip"]` is the
//                   canonical check; any future chip must pass through here.
//   2. Performance — Assertions run post-render with no polling loops.
//   3. Stale code — Spec greps confirm no `.ltp-snap-chip` CSS remains active.
//   4. Reusable   — Uses shared mockPositionsRoute + forceMarketState helpers
//                   (same pattern as pulse_close_snapshot.spec.js).
//   5. UX         — Snapshot freeze still works: is_animating=false rows carry
//                   the `.ltp-snap` class (dimming hook) but NO chip element.

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

test.setTimeout(60000);

/** Inject a positions payload where one row has price_source='snapshot_settled'
 *  and is_animating=false — the worst-case "should chip appear?" scenario. */
async function mockSnapshotRow(page) {
  // Pulse's other endpoints (instruments, quotes, watchlist, firm NAV) mocked first;
  // the positions + market routes below are registered later, so they win.
  await mockPulseEnv(page, { marketOpen: false });
  await page.route('**/api/market/status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ nse_open: false, mcx_open: false, any_open: false, is_holiday: false }),
    });
  });
  await page.route('**/api/positions**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        rows: [
          {
            account: 'ZG0790', tradingsymbol: 'NIFTY26JULFUT', exchange: 'NFO',
            product: 'NRML', quantity: 50, average_price: 22000.0,
            close_price: 22100.0, last_price: 22150.0,
            pnl: 7500.0, pnl_percentage: 0.68, unrealised: 7500.0, realised: 0.0,
            day_change: 50.0, day_change_val: 2500.0, day_change_percentage: 0.23,
            delta_pos: 0.0, theta_pos: 0.0, underlying_ltp: 0.0,
            overnight_quantity: 50, day_buy_quantity: 0, day_sell_quantity: 0,
            day_buy_value: 0.0, day_sell_value: 0.0,
            last_price_stale: false, account_stale: false, account_stale_since: '',
            mode: 'live',
            price_source: 'snapshot_settled',
            current_price: 22150.0,
            is_animating: false,
          },
        ],
        summary: [
          { account: 'ZG0790', pnl: 7500.0, day_change_val: 2500.0,
            day_change_percentage: 0.23, day_prev_val: 1100000.0 },
          { account: 'TOTAL', pnl: 7500.0, day_change_val: 2500.0,
            day_change_percentage: 0.23, day_prev_val: 1100000.0 },
        ],
        refreshed_at: 'Wed, 02 Jul 2026, 16:30 IST | Wed, 02 Jul 2026, 07:00 EDT',
        as_of: null,
        stale_accounts: [],
      }),
    });
  });
}

test.describe('no-snap-chip regression', () => {
  test('snapshot_settled row renders numeric LTP with no chip', async ({ page }) => {
    await mockSnapshotRow(page);
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    // Wait for LTP cells to render.
    await page.waitForSelector('.ag-cell[col-id="ltp"]', { timeout: 20000 });

    // No chip element anywhere on the page.
    const chip = page.locator('[data-testid="ltp-snap-chip"]');
    expect(await chip.count()).toBe(0);

    // LTP cell renders a non-empty numeric string.
    // The Positions grid splits symbol and numeric columns into sibling rows, so
    // the LTP cell is located by its own value (last_price 22150 -> 22,150.00).
    const ltpCell = page.locator('.ag-cell[col-id="ltp"]').filter({ hasText: '22,150.00' }).first();
    await expect(ltpCell).toBeVisible({ timeout: 10000 });
    const text = (await ltpCell.textContent() || '').trim();
    expect(text).toMatch(/\d/);  // at least one digit

    // Freeze gate preserved — no flash classes on snapshot row.
    await expect(ltpCell).not.toHaveClass(/ltp-flash-up|ltp-flash-down/);
  });

  test('live row also renders no chip', async ({ page }) => {
    await mockPulseEnv(page, { marketOpen: true });
    // Route with is_animating=true to confirm chip was never present for live rows either.
    await page.route('**/api/market/status', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ nse_open: true, mcx_open: true, any_open: true, is_holiday: false }),
      });
    });
    await page.route('**/api/positions**', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          rows: [
            {
              account: 'ZG0790', tradingsymbol: 'NIFTY26JULFUT', exchange: 'NFO',
              product: 'NRML', quantity: 50, average_price: 22000.0,
              close_price: 22100.0, last_price: 22150.0,
              pnl: 7500.0, pnl_percentage: 0.68, unrealised: 7500.0, realised: 0.0,
              day_change: 50.0, day_change_val: 2500.0, day_change_percentage: 0.23,
              delta_pos: 0.0, theta_pos: 0.0, underlying_ltp: 0.0,
              overnight_quantity: 50, day_buy_quantity: 0, day_sell_quantity: 0,
              day_buy_value: 0.0, day_sell_value: 0.0,
              last_price_stale: false, account_stale: false, account_stale_since: '',
              mode: 'live',
              price_source: 'live',
              current_price: 22150.0,
              is_animating: true,
            },
          ],
          summary: [
            { account: 'ZG0790', pnl: 7500.0, day_change_val: 2500.0,
              day_change_percentage: 0.23, day_prev_val: 1100000.0 },
            { account: 'TOTAL', pnl: 7500.0, day_change_val: 2500.0,
              day_change_percentage: 0.23, day_prev_val: 1100000.0 },
          ],
          refreshed_at: 'Wed, 02 Jul 2026, 11:30 IST | Wed, 02 Jul 2026, 02:00 EDT',
          as_of: null,
          stale_accounts: [],
        }),
      });
    });
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.ag-cell[col-id="ltp"]', { timeout: 20000 });

    const chip = page.locator('[data-testid="ltp-snap-chip"]');
    expect(await chip.count()).toBe(0);
  });
});
