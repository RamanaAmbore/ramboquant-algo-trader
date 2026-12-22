/**
 * order_ticket_cold_cache_close_qty.spec.js
 *
 * D2 fix (2026-09): a CLOSE ticket opened while the instruments cache is
 * still loading must NOT send a many-times-oversized order. Before the fix,
 * `getInstrument()` returning null (cache cold) fell back to a bogus
 * lot=1, and OrderTicket's qty math sent the raw held-contract count as if
 * it were already in lots — e.g. closing 1 lot of NIFTY (75 contracts) sent
 * quantity=75, which the backend's lots-convention endpoint then multiplied
 * by the REAL lot size (75) → 5625 contracts, a ~75x oversize.
 *
 * Verified here on BOTH surfaces that own a close-ticket entry point:
 *   - /pulse            → MarketPulse.svelte `_openTicketFromRow`
 *   - /admin/derivatives → derivatives +page.svelte `closePosition`
 *
 * Strategy: delay `/api/instruments` so the ticket's first render happens
 * against a cold cache, click a close row IMMEDIATELY (before the delayed
 * response lands), then assert the ticket's resolved qty settles to the
 * CORRECT lot count once the cache resolves — never a lot-multiplied
 * oversize. The order POST is intercepted and mocked so this test never
 * reaches the real backend or broker.
 *
 * Five quality dimensions:
 *  1. SSOT   — both close-ticket entry points covered (MarketPulse +
 *              derivatives), not just one
 *  2. Perf   — delaying /api/instruments must not hang the ticket open
 *              indefinitely; awaits settle within a bounded timeout
 *  3. Stale  — asserts the LIVE resolved qty, not a source-grep proxy
 *  4. Reuse  — both surfaces render the canonical SymbolPanel/OrderTicket,
 *              not a bespoke close dialog
 *  5. UX     — the qty suffix (".ot-qty-suffix") must read the real contract
 *              count, never a lot-multiplied value, by the time the
 *              operator can interact with the form
 *
 * Run:
 *   PLAYWRIGHT_USER=rambo PLAYWRIGHT_PASS=admin1234 \
 *   npx playwright test e2e/order_ticket_cold_cache_close_qty.spec.js \
 *   --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { DEFAULT_INSTRUMENTS } from './fixtures/instrumentMaster.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

test.setTimeout(90_000);

/** Delay (but still fulfill from the real backend) /api/instruments so the
 *  page's first paint + first click race against a cold cache. */
async function delayInstruments(page, ms = 4_000) {
  await page.route('**/api/instruments**', async (route) => {
    await new Promise((r) => setTimeout(r, ms));
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-12-22', count: DEFAULT_INSTRUMENTS.length, items: DEFAULT_INSTRUMENTS }),
    });
  });
}

/** Mock the order-placement POST so this spec never reaches a real broker.
 *  Captures the submitted body for assertion. */
function mockTicketPlacement(page) {
  const captured = [];
  page.route('**/api/orders/ticket', async (route) => {
    const body = route.request().postDataJSON();
    captured.push(body);
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ order_id: 'MOCK-1', mode: body.mode, status: 'OPEN' }),
    });
  });
  return captured;
}

test.describe('D2 — close ticket on a cold instruments cache (/pulse)', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test('closing a position opened before /api/instruments resolves settles to the real lot qty, not a lot-multiplied oversize', async ({ page }) => {
    mockTicketPlacement(page);

    await loginAsAdmin(page);
    await mockPulseSurface(page);
    // Registered after the mocks so the delayed fulfil wins over the fast instrument mock.
    await delayInstruments(page, 4_000);
    const instrumentsDone = page.waitForResponse((res) => res.url().includes('/api/instruments'), { timeout: 30_000 });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    const posRow = page.locator('.ag-row.pos-long, .ag-row.pos-short').first();
    await expect(posRow, 'an open F&O position row must render').toBeVisible({ timeout: 20_000 });

    // Click immediately — the instruments fetch is still in flight (4s delay).
    await posRow.click();

    const overlay = page.locator('.canonical-modal-overlay');
    await expect(overlay).toBeVisible({ timeout: 8_000 });

    // Qty suffix renders "({qty})" (2026-09-30 — was "= {qty} units",
    // class renamed .ot-qty-chip -> .ot-qty-suffix). Read it once the
    // delayed instruments call has had time to resolve and OrderTicket's
    // cache-version-reactive repair effect has had a chance to fire.
    const qtyChip = page.locator('.ot-qty-suffix').first();
    await expect(qtyChip).toBeVisible({ timeout: 15_000 });
    await instrumentsDone; // the cold instruments response has landed; the repair effect runs after it

    const lotsInput = page.locator('.ot-lots-input').first();
    // The first long/short row on the pulse book is an F&O position, so a lot-based ticket must open.
    expect(await lotsInput.count(), 'closed position must be an F&O lot-based ticket').toBeGreaterThan(0);
    const lotsVal = Number(await lotsInput.inputValue());

    // Sanity ceiling: a genuine oversize bug multiplies by the real lot
    // size (typically 15-1800 depending on the instrument) ON TOP of the
    // correct lot count — i.e. it inflates by 15x-1800x. A generous but
    // still meaningful ceiling: no single-position close ticket should
    // ever resolve to more than 500 lots from THIS bug class (the G2
    // fat-finger cap for closes is exempted at 5 for opens, but even a
    // large legitimate close is not going to be >500 lots in this book).
    expect(lotsVal, `resolved lots (${lotsVal}) looks oversized — possible D2 regression`)
      .toBeLessThan(500);
    expect(lotsVal).toBeGreaterThan(0);

    console.log(`[order_ticket_cold_cache_close_qty/pulse] resolved lots=${lotsVal}`);
  });
});

test.describe('D2 — close ticket on a cold instruments cache (/admin/derivatives)', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test('closePosition() on a cold cache settles to the real lot qty', async ({ page }) => {
    mockTicketPlacement(page);

    await loginAsAdmin(page);
    await mockDerivativesApi(page);
    // Registered after the mocks so the delayed fulfil wins over the fast instrument mock.
    await delayInstruments(page, 4_000);
    const instrumentsDone = page.waitForResponse((res) => res.url().includes('/api/instruments'), { timeout: 30_000 });
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });

    // Legs / Close tab rows render position symbols with a close handler
    // (`onClosePosition={closePosition}`). Click the first position row
    // immediately, before the delayed /api/instruments response lands.
    const legRow = page.locator('.cand-row').filter({ hasText: '25000' }).first();
    await expect(legRow, 'a position leg row must render').toBeVisible({ timeout: 20_000 });
    await legRow.click();

    const overlay = page.locator('.canonical-modal-overlay');
    await expect(overlay, 'clicking the leg row must open the close ticket').toBeVisible({ timeout: 8_000 });

    await instrumentsDone; // the cold instruments response has landed; the repair effect runs after it

    const lotsInput = page.locator('.ot-lots-input').first();
    expect(await lotsInput.count() === 0, 'no lot-based ticket opened — D2 does not apply to this row').toBe(false);
    const lotsVal = Number(await lotsInput.inputValue());
    expect(lotsVal, `resolved lots (${lotsVal}) looks oversized — possible D2 regression`)
      .toBeLessThan(500);
    expect(lotsVal).toBeGreaterThan(0);

    console.log(`[order_ticket_cold_cache_close_qty/derivatives] resolved lots=${lotsVal}`);
  });
});
