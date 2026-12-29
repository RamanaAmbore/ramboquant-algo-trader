/**
 * Exp Close drops a closed position as soon as the fill is known (#171) and re-plans at once.
 * The plan mock stays stale on purpose (it still lists the closed leg). Fake account ids.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const SYM = 'NIFTY26DEC25000PE';
const legs = [['ZZ0001', 'Z1', -50], ['ZZ0002', 'Z2', -100]].map(([account, mask, qty]) => ({
  account, qty, key: `${mask}####|NFO|${SYM}|NRML`,
}));

const planLeg = (l) => ({
  id: l.key, leg_key: l.key, account: l.key.split('|')[0], symbol: SYM, underlying: 'NIFTY', option_type: 'PE',
  strike: 25000, expiry: '2026-12-29', qty: l.qty, lots: l.qty / 50, moneyness: 'ITM', depth_pct: 1,
  pair_id: null, residual_qty: 0, needs_close: true, reason: 'ITM - physical settlement risk', order_status: null,
});

test('a filled close removes its row at once and reloads the plan', async ({ page }) => {
  const qty = { ZZ0001: -50, ZZ0002: -100 };
  let planCalls = 0;
  let socket = /** @type {any} */ (null);
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

  await loginAsAdmin(page);
  await page.clock.setFixedTime(new Date('2026-12-26T11:00:00+05:30'));
  await mockMarketStatus(page);
  await page.routeWebSocket(/\/ws\//, (ws) => { if (ws.url().includes('performance')) socket = ws; });
  await page.route('**/api/expiry/close-plan**', (r) => {
    planCalls++;
    r.fulfill(json({ generated_at: '2026-12-26T05:30:00Z', exchanges: [{ exchange: 'NFO', status: 'ok', note: '',
      netting: false, close_utc: '2026-12-29T10:00:00Z', cycle: null, pairs: [], legs: legs.map(planLeg) }] }));
  });
  await page.route('**/api/positions**', (r) => r.fulfill(json({
    rows: legs.map((l) => ({
      tradingsymbol: SYM, symbol: SYM, exchange: 'NFO', quantity: qty[l.account], opening_quantity: l.qty,
      overnight_quantity: l.qty, day_buy_quantity: qty[l.account] - l.qty, day_sell_quantity: 0, day_sell_value: 0,
      average_price: 200, last_price: 210, close_price: 195, pnl: -500, day_change_val: -50,
      unrealised_pnl: -500, realised_pnl: 0, account: l.account, source: 'live', leg_key: l.key,
    })),
    summary: [], refreshed_at: new Date().toISOString(), source: 'live', as_of: null,
  })));
  await page.route('**/api/instruments**', (r) => r.fulfill(json({ cycle_date: '2026-12-26', count: 1,
    items: [{ s: SYM, e: 'NFO', t: 'PE', ls: 50, ts: 0.05, u: 'NIFTY', x: '2026-12-29', k: 25000 }] })));
  await page.route('**/api/holdings**', (r) => r.fulfill(json({
    rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'live', as_of: null })));
  await page.route('**/api/watchlist**', (r) => r.fulfill(json({ watchlists: [], symbols: [] })));
  await page.route('**/api/simulator/status**', (r) => r.fulfill(json({ active: false })));

  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  await page.locator('#opt-legs-view').click();
  await page.getByRole('option', { name: /^Exp Close/ }).click();
  const rows = page.locator('.cand-row.expiry-band-close');
  await expect(rows).toHaveCount(2);
  await expect.poll(() => !!socket).toBe(true);
  await page.waitForTimeout(1000); // let the on-load plan requests finish
  const before = planCalls;

  qty.ZZ0001 = 0;
  socket.send(JSON.stringify({ event: 'positions_refreshed', account: 'ZZ0001', tradingsymbol: SYM, ts: Date.now() }));

  // Well inside the 30 s plan poll, although the plan itself still lists the leg.
  await expect(rows).toHaveCount(1, { timeout: 10_000 });
  await expect(rows.filter({ hasText: 'ZZ0001' })).toHaveCount(0);
  await expect(rows.filter({ hasText: 'ZZ0002' })).toHaveCount(1);
  await expect.poll(() => planCalls).toBeGreaterThan(before);
});
