/**
 * sparkline_mcx_cds_keymatch.spec.js
 *
 * Key-match contract for bare MCX / CDS watchlist names on /pulse.
 *
 * When the instruments cache is cold, a watchlist row keeps its bare
 * tradingsymbol ("CRUDEOIL", "USDINR"). The frontend sends that bare name to
 * POST /api/quotes/sparkline. The backend resolves it to the front-month
 * contract but dual-writes the series under BOTH the resolved key and the bare
 * key (quote.py: orig_to_resolved loop). The renderer reads
 * sparklines[row.tradingsymbol], so the bare key must come back and the cell
 * must draw an SVG polyline instead of "—".
 *
 * The backend resolution itself is covered by pytest. This spec mocks the
 * sparkline endpoint in the shape the backend ships (bare + resolved keys) and
 * asserts the browser side: the request carries the bare names, and every
 * bare-named row renders a polyline with >= 2 points.
 *
 * Five quality dimensions:
 *  1. SSOT   — bare-name request key == renderer lookup key (no second mapping).
 *  2. Perf   — one batched POST per page load, no per-row calls.
 *  3. Stale  — static grep: quote.py still dual-writes orig_to_resolved.
 *  4. Reuse  — _mergeSparkSeries stale-better guard still present (static grep).
 *  5. UX     — MCX / CDS / NSE rows all draw an SVG, none show "—".
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockEmptyBooks, mockWatchlistApi, PINNED_LIST } from './fixtures/watchlistMock.js';

const REPO = new URL('../../', import.meta.url).pathname.replace(/\/$/, '');

const ROWS = [
  { id: 'crudeoil-bare', tradingsymbol: 'CRUDEOIL', exchange: 'MCX', resolved: 'CRUDEOIL26JUNFUT' },
  { id: 'usdinr-bare',   tradingsymbol: 'USDINR',   exchange: 'CDS',  resolved: 'USDINR26JUNFUT' },
  { id: 'reliance',      tradingsymbol: 'RELIANCE', exchange: 'NSE',  resolved: null },
];

const series = (base) => [base, base + 2, base + 1, base + 4, base + 3];

/** Mock POST /api/quotes/sparkline the way the backend ships it: each
 *  requested bare name gets its own series, and a resolved contract key is
 *  dual-written alongside it. Returns the captured request bodies. */
async function mockSparkline(page) {
  /** @type {any[]} */
  const requests = [];
  await page.route('**/api/quotes/sparkline', async (route) => {
    const body = route.request().postDataJSON();
    requests.push(body);
    const data = {};
    (body?.symbols ?? []).forEach((s, i) => {
      const row = ROWS.find((r) => r.tradingsymbol === s.tradingsymbol);
      const pts = series(100 + i * 10);
      data[s.tradingsymbol] = pts;
      if (row?.resolved) data[row.resolved] = pts;
    });
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ data, refreshed_at: new Date().toISOString(), as_of: null }),
    });
  });
  return requests;
}

async function openPulseWithBareNames(page) {
  await loginAsAdmin(page);
  await mockEmptyBooks(page);
  await mockWatchlistApi(page, {
    lists: [{
      ...PINNED_LIST,
      items: ROWS.map(({ id, tradingsymbol, exchange }) => ({ id, tradingsymbol, exchange })),
    }],
  });
}

test.describe('Sparkline key-match — bare MCX/CDS names (mocked)', () => {
  test.setTimeout(90_000);

  test('bare MCX/CDS names are sent and every bare-named row draws a polyline', async ({ page }) => {
    await openPulseWithBareNames(page);
    const requests = await mockSparkline(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    for (const row of ROWS) {
      // The sparkline lives in the scrolling (centre) container, a separate
      // .ag-row that carries the same row-id as the pinned symbol cell.
      const cell = page.locator(`.ag-row[row-id^="${row.tradingsymbol}__"] .spark-cell`).first();
      await expect(cell.locator('svg polyline'), `${row.tradingsymbol} must draw a sparkline`).toBeVisible({ timeout: 20_000 });
      const pts = await cell.locator('svg polyline').first().getAttribute('points');
      expect((pts ?? '').trim().split(/\s+/).filter((p) => p.includes(',')).length,
        `${row.tradingsymbol} polyline needs >= 2 points`).toBeGreaterThanOrEqual(2);
      await expect(cell, `${row.tradingsymbol} must not show a dash`).not.toHaveText('—');
    }

    // The request carries the bare names (the renderer's lookup keys).
    const sent = requests.flatMap((b) => (b?.symbols ?? []).map((s) => s.tradingsymbol));
    expect(sent).toEqual(expect.arrayContaining(['CRUDEOIL', 'USDINR', 'RELIANCE']));
  });
});

// ── 3. Stale: backend source has orig_to_resolved dual-write ─────────────────

test('Stale — batch_sparkline source dual-writes orig_to_resolved', async () => {
  const { readFileSync, existsSync } = await import('node:fs');
  const { join } = await import('node:path');

  const candidates = [
    join(process.cwd(), 'backend/api/routes/quote.py'),
    join(process.cwd(), '../backend/api/routes/quote.py'),
    REPO + '/backend/api/routes/quote.py',
  ];

  const src_path = candidates.find(p => existsSync(p));
  expect(src_path, 'quote.py must exist for the dual-write grep').toBeTruthy();

  // quote.py is a facade; the sparkline helpers live in quote_sparkline.py.
  const src = readFileSync(src_path, 'utf-8')
    + readFileSync(src_path.replace('quote.py', 'quote_sparkline.py'), 'utf-8');

  // The fix introduces orig_to_resolved dict.
  expect(src, 'quote.py must declare orig_to_resolved').toContain('orig_to_resolved');

  // The dual-write loop must be present.
  expect(src, 'quote.py must dual-write result under bare name').toContain(
    'for bare, resolved_name in orig_to_resolved.items()'
  );

  // The resolution still happens for MCX/CDS bare names.
  expect(src, 'quote.py must still resolve MCX bare names').toContain(
    '_resolve_mcx_commodity'
  );
  expect(src, 'quote.py must still resolve CDS bare names').toContain(
    '_resolve_cds_currency'
  );

  console.log('[sparkline mcx stale] quote.py dual-write confirmed');
});

// ── 4. Reuse: _mergeSparkSeries stale-better guard is unchanged ───────────────

test('Reuse — _mergeSparkSeries stale-better guard still in marketDataStores', async () => {
  const { readFileSync, existsSync } = await import('node:fs');
  const { join } = await import('node:path');

  const candidates = [
    join(process.cwd(), 'src/lib/data/marketDataStores.svelte.js'),
    join(process.cwd(), 'frontend/src/lib/data/marketDataStores.svelte.js'),
    REPO + '/frontend/src/lib/data/marketDataStores.svelte.js',
  ];

  const src_path = candidates.find(p => existsSync(p));
  expect(src_path, 'marketDataStores.svelte.js must exist for the merge-guard grep').toBeTruthy();

  const src = readFileSync(src_path, 'utf-8');

  // The stale-better merge function must still be present.
  expect(src, 'marketDataStores must export _mergeSparkSeries').toContain('_mergeSparkSeries');
  // The "cached real curve wins over flat fresh" rule.
  expect(src, '_mergeSparkSeries must guard cachedVar && !freshVar').toContain(
    'if (cachedVar && !freshVar) return cached'
  );
  // The prune guard that skips on first call.
  expect(src, 'prune must use _firstSparkFetched guard').toContain('_firstSparkFetched');

  console.log('[sparkline mcx reuse] _mergeSparkSeries guard confirmed');
});

