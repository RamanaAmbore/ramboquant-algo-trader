// Regression guard: MCX positions (CRUDEOIL futures/options) must appear
// in the Positions grid on /pulse during closed hours.
//
// Root cause (2026-07-04): _positions_snapshot() in positions.py had
// `AND db.ltp IS NOT NULL` in the outer WHERE clause. MCX rows captured at
// the 15:35 IST NSE-close snapshot have ltp=NULL (MCX still open at that
// time). The outer filter dropped them so the entire CRUDEOIL book was
// invisible on the Positions grid after market close.
//
// Fix: Remove the outer `AND db.ltp IS NOT NULL` predicate. The zero-payload
// guard (NOT ltp=0 AND pnl=0 AND avg>0) is still present for Dhan phantoms.
// NULL ltp collapses to 0.0 in the reader — already correct.
//
// Fixtures: mockPulseEnv pins the book (includes CRUDEOIL26DEC8500PE on MCX)
// and the market-closed status, so the spec is deterministic and never
// touches the live dev backend.
//
// Five quality dimensions:
//   SSOT       — /api/positions and the Positions grid are one end-to-end path.
//   Correctness— MCX contract names visible in .ag-col-sym cells.
//   Performance— API probe runs before DOM, fails fast if the route breaks.
//   Reuse      — shared mockPulseEnv + loginAsAdmin.
//   UX         — checks the exact cell class operators see (ag-col-sym).

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv, PULSE_BOOK } from './fixtures/pulseEnv.js';

const CRUDEOIL_PREFIX = 'CRUDEOIL';
const CRUDEOIL_SYMBOLS = PULSE_BOOK
  .filter((r) => r.tradingsymbol.startsWith(CRUDEOIL_PREFIX))
  .map((r) => r.tradingsymbol);

test.describe('MCX CRUDEOIL positions during closed hours', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseEnv(page, { marketOpen: false });
  });

  test('/api/positions returns MCX CRUDEOIL rows in snapshot', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const symbols = await page.evaluate(async () => {
      const r = await fetch('/api/positions');
      const body = await r.json();
      return (body.rows ?? []).map((x) => x.tradingsymbol);
    });
    for (const sym of CRUDEOIL_SYMBOLS) expect(symbols).toContain(sym);
  });

  test('pulse Positions grid shows CRUDEOIL rows during closed hours', async ({ page }) => {
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    // At least one CRUDEOIL symbol must appear in the Positions grid cells.
    // The grid renders a display name ("CRUDEOIL-18DEC26-8500-PEP"), so the
    // position row is matched by its row-id (tradingsymbol) and its sym cell read.
    await expect.poll(async () => {
      for (const sym of CRUDEOIL_SYMBOLS) {
        if (await page.locator(`.ag-row[row-id^="${sym}"] .ag-col-sym`).count() > 0) return true;
      }
      return false;
    }, {
      message: `None of the CRUDEOIL positions [${CRUDEOIL_SYMBOLS.join(', ')}] appear in the Positions grid. ` +
        'Root cause was the outer AND db.ltp IS NOT NULL filter in _positions_snapshot() that dropped MCX rows with ltp=NULL.',
    }).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// Regression contract — outer ltp IS NOT NULL predicate must be absent
// ---------------------------------------------------------------------------

test('positions.py _positions_snapshot outer WHERE has no ltp IS NOT NULL', async () => {
  // Source-level guard: ensures the one-line fix (remove outer ltp IS NOT NULL)
  // is never re-introduced. We read the backend source directly from the
  // filesystem — works in both local and CI because the repo is checked out.
  const fs = await import('fs');
  const path = await import('path');

  const filePath = path.resolve(
    new URL('.', import.meta.url).pathname,
    '../../backend/api/routes/positions.py'
  );
  const src = fs.readFileSync(filePath, 'utf8');

  // The CTE (lines 61-62) is intentionally allowed to have ltp IS NOT NULL
  // as a batch anchor. Only the OUTER WHERE (post-JOIN) must NOT have it.
  // Strategy: extract the portion after the JOIN and assert the outer WHERE
  // does not repeat the predicate.
  // The OUTER query's join is the LAST one; earlier joins sit inside CTEs
  // (e.g. pnl_final) where the predicate is legitimate.
  const joinIdx = src.lastIndexOf('JOIN latest_batch lb');
  expect(joinIdx).toBeGreaterThan(-1);

  const afterJoin = src.slice(joinIdx);
  const outerWhereMatch = afterJoin.match(/WHERE db\.kind = 'positions'[\s\S]*?ORDER BY/);
  expect(outerWhereMatch, 'Could not find outer WHERE clause after JOIN').toBeTruthy();

  const outerWhere = outerWhereMatch[0];
  expect(
    outerWhere,
    'Outer WHERE must NOT contain "db.ltp IS NOT NULL" — that predicate drops ' +
    'MCX positions with ltp=NULL captured at the 15:35 IST NSE-close snapshot. ' +
    'The ltp IS NOT NULL constraint belongs only in the CTE batch anchor, not here.'
  ).not.toMatch(/db\.ltp IS NOT NULL/);
});
