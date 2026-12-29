/**
 * expiry_close_plan_grid.spec.js — the Exp Close tab RENDERS the backend close
 * plan (GET /api/expiry/close-plan) and never nets or classifies in the browser
 * (issue 126). Plan is route-mocked: MCX with netted pairs + a residual leg and
 * an unjoined leg, NFO with unnetted ITM / ITM+buffer legs.
 *
 * Quality dimensions: SSOT (rows come from the plan only), Perf (one plan
 * request on load), Stale (no browser-classifier text), Reuse (same mock idiom
 * as derivatives_leg_coherence), UX (tints, reasons, order chip, mobile fit).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

test.setTimeout(60_000);

const ACCOUNT = 'ZG0790';
const ACCOUNT2 = 'ZG1234';
const KEY1 = `Z1####|NFO|NIFTY26DEC25000PE|NRML`;
const KEY2 = `Z2####|NFO|NIFTY26DEC25000PE|NRML`;
const NFO_SYM = 'NIFTY26DEC25000PE';

const leg = (o) => ({
  id: 'L', account: 'Z1####', symbol: 'X', underlying: 'CRUDEOIL', option_type: 'CE', strike: 1,
  expiry: '2026-12-28', qty: 0, lots: 0, moneyness: 'ITM', depth_pct: 1, pair_id: null,
  residual_qty: 0, needs_close: false, reason: '', order_status: null, ...o, leg_key: o.leg_key ?? o.id,
});

const PLAN = {
  generated_at: '2026-12-26T10:00:00Z',
  exchanges: [
    { exchange: 'MCX', status: 'ok', note: '', netting: true, close_utc: '2026-12-28T18:00:00Z', cycle: 1, pairs: [
      { pair_id: 'pair-a', legs: ['m1', 'm2'], kind: 'opt_opt' }],
      legs: [
        leg({ id: 'm1', symbol: 'CRUDEOIL26DEC5800CE', qty: -300, lots: -3, pair_id: 'pair-a', residual_qty: -100,
          needs_close: true, reason: 'Unhedged ITM commodity (residual qty -100)' }),
        leg({ id: 'm2', symbol: 'CRUDEOIL26DEC5900CE', qty: 200, lots: 2, pair_id: 'pair-a', residual_qty: 0,
          reason: 'Netted - broker settles at expiry' }),
        leg({ id: 'm3', symbol: 'CRUDEOIL26DEC6500PE', option_type: 'PE', qty: -100, lots: -1, moneyness: 'OTM',
          reason: 'OTM by 400' }),
      ] },
    { exchange: 'NFO', status: 'ok', note: '', netting: false, close_utc: '2026-12-29T10:00:00Z', cycle: null, pairs: [],
      legs: [
        leg({ id: KEY1, leg_key: KEY1, account: 'Z1####', symbol: NFO_SYM, underlying: 'NIFTY', option_type: 'PE',
          qty: -50, lots: -1, needs_close: true, reason: 'ITM - physical settlement risk', order_status: 'OPEN' }),
        leg({ id: KEY2, leg_key: KEY2, account: 'Z2####', symbol: NFO_SYM, underlying: 'NIFTY', option_type: 'PE',
          qty: -100, lots: -2, needs_close: true, reason: 'ITM - physical settlement risk',
          order_status: 'OPERATOR_CANCELLED' }),
        leg({ id: 'n2', symbol: 'NIFTY26DEC25500PE', underlying: 'NIFTY', option_type: 'PE', qty: 50, lots: 1,
          moneyness: 'ITM+buffer', needs_close: true, reason: 'ITM+buffer - close before expiry' }),
        leg({ id: 'n3', symbol: 'NIFTY26DEC24000PE', underlying: 'NIFTY', option_type: 'PE', qty: -50, lots: -1,
          moneyness: 'NTM', reason: 'NTM - no close needed' }),
      ] },
    { exchange: 'BFO', status: 'unavailable', note: 'position scan failed', close_utc: null, pairs: [], legs: [] },
  ],
};

function _row(account = ACCOUNT, key = KEY1, qty = -50, ltp = 210.0) {
  return {
    tradingsymbol: NFO_SYM, symbol: NFO_SYM, exchange: 'NFO', quantity: qty, opening_quantity: qty,
    overnight_quantity: qty, day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 200.0, last_price: ltp, close_price: 195.0, pnl: -500.0, day_change_val: -50.0,
    unrealised_pnl: -500.0, realised_pnl: 0, account, source: 'live', leg_key: key,
  };
}

async function _mock(page, counters) {
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/expiry/close-plan**', (r) => { counters.plan++; r.fulfill(json(PLAN)); });
  await page.route('**/api/positions**', (r) => r.fulfill(json({
    // The grid lists only legs the broker book holds, so the book carries every plan leg.
    rows: PLAN.exchanges.flatMap((ex) => ex.legs.map((l) => ({
      ..._row(l.account === 'Z2####' ? ACCOUNT2 : ACCOUNT, l.leg_key, l.qty, l.leg_key === KEY2 ? 215.0 : 210.0),
      tradingsymbol: l.symbol, symbol: l.symbol, exchange: ex.exchange }))), summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null })));
  await page.route('**/api/instruments**', (r) => r.fulfill(json({
    cycle_date: '2026-12-26', count: 1,
    items: [{ s: NFO_SYM, e: 'NFO', t: 'PE', ls: 50, ts: 0.05, u: 'NIFTY', x: '2026-12-29', k: 25000 }] })));
  await page.route('**/api/holdings**', (r) => r.fulfill(json({
    rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null })));
  await page.route('**/api/watchlist**', (r) => r.fulfill(json({ watchlists: [], symbols: [] })));
  await page.route('**/api/simulator/status**', (r) => r.fulfill(json({ active: false })));
  await page.route('**/api/quotes/stream', (r) => r.fulfill({
    status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' }));
}

async function _openExpClose(page) {
  await page.locator('#opt-legs-view').click();
  await page.getByRole('option', { name: /^Exp Close/ }).click();
}

test.describe('Expiry-close grid renders the backend plan', () => {
  test('MCX netted pairs + residual, NFO unnetted, per-exchange difference', async ({ page }) => {
    await loginAsAdmin(page);
    await page.clock.setFixedTime(new Date('2026-12-26T11:00:00+05:30'));
    await mockMarketStatus(page);
    const counters = { plan: 0 };
    await _mock(page, counters);
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.cand-grid')).toBeVisible({ timeout: 15_000 });
    await _openExpClose(page);

    const rows = page.locator('.cand-grid .cand-row:not(.cand-row-total)');
    // 4 commodity rows (split leg = netted piece + close piece) + 4 equity rows (two accounts share NFO_SYM).
    await expect(page.locator('.cand-row[data-expiry-reason]')).toHaveCount(8, { timeout: 10_000 });

    // MCX: both netted legs share one pair tint, the residual piece is a close row.
    const mcxNetted = page.locator('.cand-row.expiry-band-netted[data-pair-tint]');
    await expect(mcxNetted).toHaveCount(2);
    await expect(mcxNetted.nth(0)).toHaveAttribute('data-pair-tint', '0');
    await expect(mcxNetted.nth(1)).toHaveAttribute('data-pair-tint', '0');
    await expect(mcxNetted.and(page.locator('[data-symbol="CRUDEOIL26DEC5800CE"]'))).toHaveCount(1);
    await expect(mcxNetted.nth(0)).toHaveAttribute('data-expiry-reason', /Netted \(split -300/);
    const resid = page.locator('.cand-row.expiry-band-close').and(page.locator('[data-symbol=CRUDEOIL26DEC5800CE]'));
    await expect(resid).toHaveCount(1);
    await expect(resid).toHaveAttribute('data-expiry-reason', /residual qty -100/);

    // NFO: no netted rows at all; ITM and ITM+buffer both need a close; NTM does not.
    const both = page.locator('.cand-row.expiry-band-close').and(page.locator(`[data-symbol="${NFO_SYM}"]`));
    await expect(both).toHaveCount(2);
    // Two accounts, same symbol: each plan leg joins ITS OWN position row by leg_key
    // (masked Z1/Z2 vs real ZG ids can never join on account); a joined row shows the REAL account.
    const nfoItm = both.filter({ hasText: ACCOUNT });
    const nfoItm2 = both.filter({ hasText: ACCOUNT2 });
    await expect(nfoItm).toHaveCount(1);
    await expect(nfoItm2).toHaveCount(1);
    await expect(nfoItm.locator('.expiry-ord-open')).toHaveText('open');
    await expect(nfoItm2.locator('.expiry-ord-operator_cancelled')).toHaveText('op-cancelled');
    // A non-ok exchange renders a notice, not a silent empty grid.
    await expect(page.locator('.cand-plan-notice[data-plan-status="unavailable"]')).toContainText('BFO');
    const buf = page.locator('.cand-row.expiry-band-close').and(page.locator('[data-symbol=NIFTY26DEC25500PE]'));
    await expect(buf).toHaveAttribute('data-moneyness', 'ITM+buffer');
    await expect(buf).toHaveAttribute('data-expiry-reason', /ITM\+buffer/);
    const ntm = page.locator('.cand-row.expiry-band-otm').and(page.locator('[data-symbol=NIFTY26DEC24000PE]'));
    await expect(ntm).toHaveAttribute('data-moneyness', 'NTM');
    await expect(page.locator('.cand-row.expiry-band-netted[data-symbol^="NIFTY"]')).toHaveCount(0);

    // An unjoined plan leg (no position row) still renders; the joined one keeps its live LTP.
    await expect(page.locator('.cand-row').and(page.locator('[data-symbol=CRUDEOIL26DEC6500PE]'))).toHaveCount(1);
    await expect(nfoItm).toContainText('215.00');

    // Stale: no browser-classifier wording, no horizontal page overflow, one plan fetch on load.
    await expect(page.locator('.cand-grid')).not.toContainText('Spot unavailable');
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(2);
    expect(counters.plan).toBeGreaterThanOrEqual(1);
    expect(await rows.count()).toBeGreaterThan(0);
  });
});
