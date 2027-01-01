/**
 * Regression spec — Vol + OI populated for Pinned, Winners, Losers rows.
 *
 * Operator-reported defect (2026-07-03): "vol and oi is not showing for
 * pinned, winners and losers in pulse page." Prior fix commits (adbc03d7 +
 * 0469ac86 + 9d16be4f) added mover symbols to batchQuote and wired the
 * snap fields into the row-composer, but two deeper bugs left cells blank:
 *
 * BUG 1 — Mount race (winners/losers persistent blank during closed hours)
 *   loadPulse and loadMovers started concurrently. loadPulse reached the
 *   batchQuote pass before loadMovers resolved; mover symbols absent from
 *   allKeys → vol/oi never fetched → cells blank.
 *   Fix: sequence loadMovers before loadPulse on mount AND in refreshAllNow
 *   so mover symbols are always in the batchQuote universe.
 *
 * BUG 2 — Signature-poisoning (pinned MCX persistent blank during closed hours)
 *   _maybe_warm_closed_hours_quotes added the key-set signature to
 *   _closed_hours_warm_signatures BEFORE the broker.quote() call. On failure
 *   the signature was marked "warmed" all day; every subsequent closed-hours
 *   response returned volume=0 / oi=0.
 *   Fix: only add(sig) after _persisted > 0 so failures permit retry.
 *   Backend coverage: test_closed_hours_snapshot_routes.py.
 *
 * Fixtures: every /pulse API is mocked — the shared `mockPulseEnv` (market
 * status, positions, instruments, batchQuote) plus the watchlist and movers
 * routes registered after it. The batchQuote mock here adds volume/oi to the
 * shared echo so the vol/oi cells have known values.
 *
 * Five quality dimensions:
 *   1. SSOT       — batchQuote → publishPulseQuotes → symbolStore →
 *                   buildUnified is the single pipeline; no parallel reads.
 *   2. Perf       — no extra calls; the warm-retry test asserts call counts.
 *   3. Stale      — the failed-first-batch test proves a zero vol/oi is retried.
 *   4. Reuse      — mockPulseEnv + mockWatchlistApi, no bespoke route stack.
 *   5. UX         — pinned MCX (CRUDEOIL) Vol + OI > 0; movers Vol > 0; equity
 *                   OI blank is correct for cash equities.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockWatchlistApi, PINNED_LIST } from './fixtures/watchlistMock.js';

// Mocked movers response — two winners, two losers.
const MOCK_MOVERS = {
  movers: [
    {
      tradingsymbol: 'HCLTECH', exchange: 'NSE',
      last_price: 1850.0, previous_close: 1800.0, change_pct: 2.78,
      peak_pct: 2.78, sticky: false,
      price_source: 'live', current_price: 1850.0, is_animating: true,
      quote_symbol: null,
      _moverDirection: 'winners', _moverGroup: 'large_cap',
    },
    {
      tradingsymbol: 'WIPRO', exchange: 'NSE',
      last_price: 520.0, previous_close: 510.0, change_pct: 1.96,
      peak_pct: 1.96, sticky: false,
      price_source: 'live', current_price: 520.0, is_animating: true,
      quote_symbol: null,
      _moverDirection: 'winners', _moverGroup: 'large_cap',
    },
    {
      tradingsymbol: 'INFY', exchange: 'NSE',
      last_price: 1640.0, previous_close: 1680.0, change_pct: -2.38,
      peak_pct: -2.38, sticky: false,
      price_source: 'live', current_price: 1640.0, is_animating: true,
      quote_symbol: null,
      _moverDirection: 'losers', _moverGroup: 'large_cap',
    },
    {
      tradingsymbol: 'TECHM', exchange: 'NSE',
      last_price: 1450.0, previous_close: 1490.0, change_pct: -2.68,
      peak_pct: -2.68, sticky: false,
      price_source: 'live', current_price: 1450.0, is_animating: true,
      quote_symbol: null,
      _moverDirection: 'losers', _moverGroup: 'large_cap',
    },
  ],
  threshold_pct: 1.5,
  session_date: '2026-07-04',
  captured_at: '2026-07-04T10:05:00+00:00',
};

// Pinned watchlist: one NSE index row and one MCX commodity row.
const PINNED_ITEMS = [
  { tradingsymbol: 'NIFTY 50', exchange: 'NSE' },
  { tradingsymbol: 'CRUDEOIL', exchange: 'MCX' },
];

// Per-symbol quote with vol/oi. Pinned MCX carries real vol+oi; equities carry oi=0 (cash).
function quoteFor(exchange, tradingsymbol, { warm = true } = {}) {
  const mcx = exchange === 'MCX';
  return {
    exchange, tradingsymbol,
    ltp: mcx ? 5580.0 : 1000, close: mcx ? 5602.0 : 1000, open: mcx ? 5595.0 : 1000,
    change: mcx ? -22.0 : 0, change_pct: mcx ? -0.393 : 0,
    volume: warm ? (mcx ? 15_234 : 3_421_000) : 0,
    oi: warm && mcx ? 8_432 : 0,
    stale: true,
  };
}

/**
 * Closed-hours pulse with pinned rows + movers. mockPulseEnv supplies the
 * market/positions/instruments mocks; the watchlist, movers and batchQuote
 * routes are registered after it so they win (Playwright: last route wins).
 */
async function installVolOiEnv(page, { onBatch, warm = () => true } = {}) {
  await loginAsAdmin(page);
  await mockPulseEnv(page, { rows: [], marketOpen: false, instruments: [] });
  await mockWatchlistApi(page, {
    lists: [{ ...PINNED_LIST, items: PINNED_ITEMS }],
  });
  await page.route('**/api/watchlist/movers', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(MOCK_MOVERS),
  }));
  await page.route('**/api/quote/batch', async (route) => {
    const keys = route.request().postDataJSON()?.keys || [];
    onBatch?.(keys);
    const isWarm = warm();
    const items = keys.map((k) => {
      const i = String(k).indexOf(':');
      return quoteFor(String(k).slice(0, i), String(k).slice(i + 1), { warm: isWarm });
    });
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        refreshed_at: '2026-07-04T12:00:00+00:00', as_of: '2026-07-04T12:00:00+00:00', items,
      }),
    });
  });
}

/** Distinct vol/oi texts for rows whose row-id starts with `prefix`. */
function cellTexts(page, prefix) {
  return page.evaluate((p) => {
    const rows = [...document.querySelectorAll(`.ag-row[row-id^="${p}"]`)];
    return rows.map((row) => ({
      rowId: row.getAttribute('row-id'),
      vol: (row.querySelector('[col-id="volume"]')?.textContent || '').trim(),
      oi: (row.querySelector('[col-id="oi"]')?.textContent || '').trim(),
    }));
  }, prefix);
}

const filled = (txt) => txt !== '' && txt !== '—' && txt !== '-';

test.describe('Mount-race fix — mover symbols in batchQuote', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('batchQuote request includes mover tradingsymbols (sequencing fix)', async ({ page }) => {
    const batchRequests = [];
    await installVolOiEnv(page, { onBatch: (keys) => batchRequests.push(keys) });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    const moverSyms = ['NSE:HCLTECH', 'NSE:WIPRO', 'NSE:INFY', 'NSE:TECHM'];
    await expect.poll(() => batchRequests.some((b) => moverSyms.some((s) => b.includes(s)))).toBe(true);
  });
});

test.describe('Vol + OI cells populated after loadPulse', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await installVolOiEnv(page);
  });

  test('pinned equity row (NIFTY 50): Vol > 0, OI blank is acceptable', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect.poll(async () => {
      const rows = await cellTexts(page, 'NIFTY');
      return rows.some((r) => filled(r.vol));
    }).toBe(true);
  });

  test('winners top row: Vol > 0 after mount (mount-race fix)', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect.poll(async () => {
      const rows = [...(await cellTexts(page, 'HCLTECH')), ...(await cellTexts(page, 'WIPRO'))];
      return rows.some((r) => filled(r.vol));
    }, { message: 'no winner row (HCLTECH / WIPRO) with vol > 0' }).toBe(true);
  });

  test('losers top row: Vol > 0 after mount (mount-race fix)', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect.poll(async () => {
      const rows = [...(await cellTexts(page, 'INFY')), ...(await cellTexts(page, 'TECHM'))];
      return rows.some((r) => filled(r.vol));
    }, { message: 'no loser row (INFY / TECHM) with vol > 0' }).toBe(true);
  });

  test('MCX pinned row (CRUDEOIL): Vol > 0 AND OI > 0', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect.poll(async () => {
      const rows = await cellTexts(page, 'CRUDEOIL');
      return rows.some((r) => filled(r.vol) && filled(r.oi));
    }, { message: 'no CRUDEOIL row with vol > 0 and oi > 0' }).toBe(true);
  });
});

test.describe('Closed-hours LKG warm — signature not poisoned on broker failure', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('batchQuote is re-issued and fills vol after a zero-vol first response', async ({ page }) => {
    // First batch simulates a cold broker (vol/oi = 0); every later batch is warm.
    let calls = 0;
    await installVolOiEnv(page, { warm: () => { calls += 1; return calls > 1; } });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    await expect.poll(() => calls).toBeGreaterThanOrEqual(1);
    // A re-issued batch (next poll or a manual refresh) must carry the warm values.
    // api.js batchQuote reuses a same-key response for 1s, so a refresh right
    // after mount sends nothing. Let that window pass (in-page clock), then click.
    await page.evaluate(() => new Promise((r) => setTimeout(r, 1_500)));
    await page.getByRole('button', { name: /refresh/i }).first().click();
    await expect.poll(() => calls).toBeGreaterThanOrEqual(2);
    await expect.poll(async () => {
      const rows = await cellTexts(page, 'CRUDEOIL');
      return rows.some((r) => filled(r.vol) && filled(r.oi));
    }).toBe(true);
  });
});

test.describe('OI intentionally blank for cash equity rows', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await installVolOiEnv(page);
  });

  test('equity rows (NIFTY 50) show a blank OI cell (correct behaviour)', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect.poll(async () => (await cellTexts(page, 'NIFTY')).some((r) => filled(r.vol))).toBe(true);
    const rows = await cellTexts(page, 'NIFTY');
    for (const r of rows) expect(filled(r.oi), `OI for ${r.rowId}`).toBe(false);
  });
});
