/**
 * Stateful mock for the /api/orders/drafts CRUD endpoints (payoffDrafts store).
 *
 * Specs that touch draft positions intercept every drafts call here, so they
 * never create or delete rows in the dev database. The mock records each call
 * (method + id) so a spec can assert exactly which drafts were deleted.
 */

/**
 * Builds a `{ROOT}{YY}{MMM}FUT` symbol (e.g. "NIFTY27MARFUT") for a month
 * safely in the future relative to whenever this suite actually runs — a
 * hardcoded month/year goes stale and expires off the real instrument
 * master, silently dropping the mocked draft row (MarketPulse's row build
 * drops any draft whose symbol can't be resolved; see instrumentGate.js's
 * own docstring). +3 months gives margin against running near a month
 * boundary, since the exact monthly-expiry date varies by root/exchange.
 * Deliberately +1 (near month), not further out: NSE/MCX only keep a
 * handful of months forward listed on the real instrument master at any
 * time, so a far-month guess risks NOT being listed yet, which drops the
 * draft row exactly the same way an already-expired symbol does. Near
 * month is always listed and always still unexpired, since it only
 * expires at ITS OWN month's end, never partway through.
 * `monthAbbr(offsetMonths)` is exported too, for a spec's own locator text
 * (e.g. `{ hasText: monthAbbr(1) + yearSuffix(1) }`) to stay in sync.
 */
const MONTH_ABBR = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];

function futureContractDate(offsetMonths = 1) {
  const d = new Date();
  d.setUTCMonth(d.getUTCMonth() + offsetMonths);
  return d;
}

export function monthAbbr(offsetMonths = 1) {
  return MONTH_ABBR[futureContractDate(offsetMonths).getUTCMonth()];
}

export function yearSuffix(offsetMonths = 1) {
  return String(futureContractDate(offsetMonths).getUTCFullYear()).slice(-2);
}

export function futSymbol(root, offsetMonths = 1) {
  return `${root}${yearSuffix(offsetMonths)}${monthAbbr(offsetMonths)}FUT`;
}

export const DRAFT_ROWS = [
  { id: 9001, symbol: futSymbol('NIFTY'), exchange: 'NFO', transaction_type: 'BUY',
    quantity: 75, initial_price: 25000, account: 'ZG0790' },
  { id: 9002, symbol: futSymbol('CRUDEOIL'), exchange: 'MCX', transaction_type: 'SELL',
    quantity: 100, initial_price: 6500, account: 'ZG0790' },
];

/**
 * @param {import('@playwright/test').Page} page
 * @param {Array<object>} [initialRows]
 * @returns {Promise<{ rows: object[], calls: Array<{method: string, id: number|null}> }>}
 */
export async function mockDrafts(page, initialRows = DRAFT_ROWS) {
  const state = { rows: initialRows.map((r) => ({ ...r })), calls: [] };
  await page.route(/\/api\/orders\/drafts(\/\d+)?(\?.*)?$/, async (route) => {
    const req = route.request();
    const method = req.method();
    const idMatch = new URL(req.url()).pathname.match(/\/drafts\/(\d+)$/);
    const id = idMatch ? Number(idMatch[1]) : null;
    state.calls.push({ method, id });
    const json = (body, status = 200) => route.fulfill({
      status, contentType: 'application/json', body: JSON.stringify(body),
    });
    if (method === 'GET') return json(state.rows);
    if (method === 'DELETE') {
      state.rows = state.rows.filter((r) => r.id !== id);
      return json({ ok: true });
    }
    if (method === 'POST') {
      const body = req.postDataJSON() || {};
      const row = { id: 9100 + state.calls.length, ...body, initial_price: body.price };
      state.rows.push(row);
      return json({ id: row.id });
    }
    if (method === 'PATCH') {
      const body = req.postDataJSON() || {};
      state.rows = state.rows.map((r) => (r.id === id ? { ...r, ...body, initial_price: body.price } : r));
      return json(state.rows.find((r) => r.id === id) || { id });
    }
    return json({ detail: 'not mocked' }, 405);
  });
  return state;
}


/**
 * Instrument-master rows for the draft futures in `rows` (and a NIFTY option so the page has an
 * underlying), shaped like `/api/instruments` items. Specs pass this as `items` to
 * mockDerivativesApi so a draft ALWAYS resolves — the previous gate waited minutes on the live
 * 8.4MB instrument master and skipped when it was cold (and silently broke whenever a hardcoded
 * contract month expired off the real master).
 * @param {Array<{symbol:string, exchange?:string}>} rows
 */
export function draftInstrumentItems(rows) {
  const items = [];
  for (const r of rows) {
    const m = String(r.symbol).match(/^([A-Z&-]+?)(\d{2})([A-Z]{3})FUT$/);
    if (!m) continue;
    const mon = MONTH_ABBR.indexOf(m[3]) + 1;
    const x = `20${m[2]}-${String(mon).padStart(2, '0')}-28`;
    items.push({ s: r.symbol, e: r.exchange || 'NFO', t: 'FUT', ls: r.exchange === 'MCX' ? 100 : 25, ts: 0.05, u: m[1], x, k: 0 });
  }
  return items;
}
