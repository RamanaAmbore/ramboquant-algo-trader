import { FUTURE_EXPIRY } from './futureExpiry.js';
// Mock GET /api/expiry/close-plan from the mocked position rows, so specs that open
// the Expiry tab get the legs the backend plan would carry (the tab renders only
// plan legs, joined to the position rows by leg_key). Rows are tagged in place.
export function legKeyOf(r) {
  return `${r.account}|${r.exchange}|${r.tradingsymbol}|${r.product || 'NRML'}`;
}

export async function mockClosePlanFromRows(page, rows) {
  const byExchange = {};
  for (const r of rows) {
    r.leg_key = r.leg_key || legKeyOf(r);
    const sym = r.tradingsymbol || '';
    const opt = /(CE|PE)$/.exec(sym);
    (byExchange[r.exchange] ||= []).push({
      id: r.leg_key, leg_key: r.leg_key, account: r.account, symbol: sym,
      product: r.product || 'NRML', option_type: opt ? opt[1] : 'FUT', strike: r.strike ?? null,
      underlying: (/^[A-Z]+/.exec(sym) || [''])[0], expiry: FUTURE_EXPIRY, qty: r.quantity,
      lots: null, moneyness: 'ITM', depth_pct: 1, pair_id: null, residual_qty: r.quantity,
      needs_close: r.quantity < 0, reason: 'ITM', reason_code: 'itm', order_status: null, order_id: null,
    });
  }
  const exchanges = Object.entries(byExchange).map(([exchange, legs]) => ({
    exchange, status: 'ok', note: '', netting: exchange === 'MCX', close_utc: '2026-12-31T10:00:00Z',
    minutes_to_close: 600, cycle: null, pairs: [], legs,
  }));
  await page.route('**/api/expiry/close-plan**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ generated_at: new Date().toISOString(), exchanges }),
  }));
}
