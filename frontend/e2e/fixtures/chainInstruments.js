/**
 * Deterministic /api/instruments master for Chain-tab specs.
 *
 * The real endpoint returns ~150k rows (and is slow / contended on a shared
 * dev box); the Chain tab only needs a futures row plus CE/PE rows across a
 * few expiries for the underlyings a spec opens. Expiries are relative to
 * "now" so the fixture never goes stale.
 *
 * Underlyings: NIFTY + BANKNIFTY (NFO, 3 expiries) and GOLD (MCX, 2 expiries).
 */

const DAY = 86_400_000;
const iso = (offsetDays) => new Date(Date.now() + offsetDays * DAY).toISOString().slice(0, 10);

/** @param {string} u @param {string} e @param {number} ls @param {number} ts @param {number[]} offsets @param {number[]} strikes */
function family(u, e, ls, ts, offsets, strikes) {
  /** @type {any[]} */
  const items = [];
  const seenFut = new Set();
  const MON = ['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'];
  offsets.forEach((off) => {
    const x = iso(off);
    const yy = x.slice(2, 4);
    const m = Number(x.slice(5, 7));
    const dd = x.slice(8, 10);
    // Kite weekly-option tradingsymbol shape: <U><yy><m|O|N|D><dd><strike><CE|PE>
    const mc = m < 10 ? String(m) : 'OND'[m - 10];
    const futSym = `${u}${yy}${MON[m - 1]}FUT`;
    if (!seenFut.has(futSym)) {
      seenFut.add(futSym);
      items.push({ s: futSym, e, t: 'FUT', ls, ts, u, x, k: 0 });
    }
    for (const k of strikes) {
      items.push({ s: `${u}${yy}${mc}${dd}${k}CE`, e, t: 'CE', ls, ts, u, x, k });
      items.push({ s: `${u}${yy}${mc}${dd}${k}PE`, e, t: 'PE', ls, ts, u, x, k });
    }
  });
  return items;
}

const range = (from, to, step) => Array.from({ length: Math.floor((to - from) / step) + 1 }, (_, i) => from + i * step);

const OFFSETS = { NIFTY: [10, 17, 45], BANKNIFTY: [12, 40, 70], GOLD: [20, 50] };

export function chainInstrumentItems() {
  return [
    ...family('NIFTY', 'NFO', 75, 0.05, OFFSETS.NIFTY, range(20000, 28000, 50)),
    ...family('BANKNIFTY', 'NFO', 35, 0.05, OFFSETS.BANKNIFTY, range(48000, 60000, 100)),
    ...family('GOLD', 'MCX', 100, 1, OFFSETS.GOLD, range(120000, 135000, 500)),
  ];
}

/** @param {import('@playwright/test').Page} page */
export async function mockChainInstruments(page) {
  const items = chainInstrumentItems();
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: iso(0), count: items.length, items }),
  }));
}

/**
 * Symbol + ISO expiry of the fixture option for `underlying` at expiry index
 * `idx` (0 = nearest), strike `k`, type 'CE' | 'PE'. Matches `chainInstrumentItems()`.
 * @param {string} underlying @param {number} idx @param {number} k @param {'CE'|'PE'} t
 */
export function fixtureOption(underlying, idx, k, t) {
  const item = chainInstrumentItems().find(
    (i) => i.u === underlying && i.k === k && i.t === t && i.x === iso(OFFSETS[underlying][idx]),
  );
  if (!item) throw new Error(`no fixture option ${underlying} #${idx} ${k}${t}`);
  return item;
}
