/**
 * derivatives_draft_pnl_at_spot.spec.js (issue 129)
 *
 * The payoff chart shifts its today curve so the value at spot equals the P&L of
 * the enabled legs. Draft rows carry no broker `pnl`, so they counted as 0 and
 * the curve read about 0 at spot. It must read (ltp - entry) * qty.
 * All APIs mocked, synthetic numbers.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockDrafts, futSymbol, draftInstrumentItems } from './fixtures/draftsMock.js';
import { blockLiveTicks, mockDerivativesApi, defaultStrategy, optionRow } from './fixtures/derivMock.js';

test.setTimeout(60_000);

const SYM = futSymbol('NIFTY', 1);
const REAL_SYM = futSymbol('NIFTY', 2);
const ENTRY = 24800;
const REAL_ENTRY = 24900;
const LTP = 25000;
const QTY = 75;
const REAL_QTY = 50;
// Added to the mocked today curve so it differs from the legs' P&L: the
// assertion then proves the offset calibrates the curve.
const TIME_VALUE = 4000;
const DRAFT_PNL = (LTP - ENTRY) * QTY;             // 15,000
const REAL_PNL = (LTP - REAL_ENTRY) * REAL_QTY;    //  5,000

/** "−2.10L" / "₹15,000" -> signed number. */
function money(text) {
  const t = String(text || '').replace(/,/g, '');
  const m = t.match(/([\d.]+)\s*(Cr|K|L)?/i);
  if (!m) return NaN;
  const mult = { k: 1e3, l: 1e5, cr: 1e7 }[(m[2] || '').toLowerCase()] || 1;
  return (/[-−]/.test(t) ? -1 : 1) * parseFloat(m[1]) * mult;
}

/** [today, expiry] at spot, from the pill's "Market / Model / Exp". */
async function atSpot(page) {
  const pill = page.getByTestId('payoff-exp-pill-hit');
  if (!(await pill.count())) return null;
  const parts = String(await pill.getAttribute('aria-label')).split(' / ');
  return [money(parts.at(-2)), money(parts.at(-1))];
}

async function expectAtSpot(page, today, expiry) {
  await expect.poll(async () => (await atSpot(page))?.map((v) => Math.round(v / 100) * 100), { timeout: 20_000 })
    .toEqual([today, expiry]);
}

/** Curves the mocked backend returns for exactly the legs it was sent. */
function strategyFor(legs) {
  const at = (spot) => legs.reduce((s, l) => s + (spot - l.avg_cost) * l.qty, 0);
  return {
    ...defaultStrategy(SYM, LTP),
    legs: legs.map((l) => ({ symbol: l.symbol, qty: l.qty, avg_cost: l.avg_cost, ltp: LTP, ltp_source: 'live',
      opt_type: 'FUT', strike: 0, greeks: { delta: 1, gamma: 0, theta: 0, vega: 0, rho: 0 } })),
    payoff: [0.8, 0.9, 1, 1.1, 1.2].map((k) => ({
      spot: LTP * k, today_value: at(LTP * k) + TIME_VALUE, expiry_value: at(LTP * k),
    })),
  };
}

const REAL_ROW = optionRow({ symbol: REAL_SYM, account: 'ZG0001', qty: REAL_QTY, avgCost: REAL_ENTRY, ltp: LTP,
  extra: { underlying_ltp: LTP } });

async function open(page, { side = 'BUY', real = false } = {}) {
  const rows = [{ id: 9401, symbol: SYM, exchange: 'NFO', transaction_type: side,
    quantity: QTY, initial_price: ENTRY, account: 'ZG0001' }];
  await loginAsAdmin(page);
  await mockMarketStatus(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page, {
    rows: real ? [REAL_ROW] : [], items: draftInstrumentItems([...rows, { symbol: REAL_SYM }]),
  });
  // Registered last, so it wins over the static strategy mock above.
  await page.route('**/api/options/strategy-analytics**', (r) => r.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify(strategyFor(r.request().postDataJSON().legs)),
  }));
  await mockDrafts(page, rows);
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.cand-row.cand-draft').first()).toBeVisible({ timeout: 30_000 });
  await expect(page.locator('.payoff-stats')).toHaveAttribute('data-leg-count', real ? '2' : '1', { timeout: 20_000 });
}

const draftBox = (page) => page.locator('.cand-row.cand-draft').first()
  .locator('input[type="checkbox"]:not(.cand-draft-select)').first();

test.describe('A draft leg affects the payoff chart (#129)', () => {
  for (const [side, sign] of [['BUY', 1], ['SELL', -1]]) {
    test(`${side} draft alone reads (ltp - entry) * qty at spot on both curves`, async ({ page }) => {
      await open(page, { side });
      await expectAtSpot(page, sign * DRAFT_PNL, sign * DRAFT_PNL);
    });
  }

  test('draft alone unticked clears both curves; re-ticked restores it', async ({ page }) => {
    await open(page);
    await expectAtSpot(page, DRAFT_PNL, DRAFT_PNL);
    await draftBox(page).uncheck();
    // Nothing left to price: the chart drops its curves (and so both values).
    await expect.poll(() => atSpot(page), { timeout: 20_000 }).toBeNull();
    // Still gone once the underlying spot quote has landed (it drew a zero line).
    await page.waitForTimeout(3_000);
    expect(await atSpot(page)).toBeNull();
    await draftBox(page).check();
    await expectAtSpot(page, DRAFT_PNL, DRAFT_PNL);
  });

  test('draft plus a real position: both curves add them; unticking the draft removes only it', async ({ page }) => {
    await open(page, { real: true });
    await expectAtSpot(page, REAL_PNL + DRAFT_PNL, REAL_PNL + DRAFT_PNL);
    await draftBox(page).uncheck();
    await expectAtSpot(page, REAL_PNL, REAL_PNL);
    await draftBox(page).check();
    await expectAtSpot(page, REAL_PNL + DRAFT_PNL, REAL_PNL + DRAFT_PNL);
  });
});

// The Legs TOTAL row adds the ticked draft rows (#180); Day P&L stays broker-only.
const totalCells = (page) => page.locator('.cand-row-total:visible .cand-pnl');
const totalDay = async (page) => (await totalCells(page).nth(0).innerText()).trim();
const expectTotal = (page, value) => expect
  .poll(async () => Math.round(money(await totalCells(page).nth(1).innerText()) / 100) * 100, { timeout: 20_000 })
  .toBe(value);

test.describe('Draft legs count in the Legs TOTAL row (#180)', () => {
  test('draft alone: TOTAL P&L equals the draft row, and drops out when unticked', async ({ page }) => {
    await open(page);
    await expectTotal(page, DRAFT_PNL);
    await draftBox(page).uncheck();
    await expectTotal(page, 0);
  });

  test('draft plus a real position: TOTAL adds both; Day P&L ignores the draft', async ({ page }) => {
    await open(page, { real: true });
    await expectTotal(page, REAL_PNL + DRAFT_PNL);
    const day = await totalDay(page);
    await draftBox(page).uncheck();
    await expectTotal(page, REAL_PNL);
    expect(await totalDay(page)).toBe(day);
  });
});
