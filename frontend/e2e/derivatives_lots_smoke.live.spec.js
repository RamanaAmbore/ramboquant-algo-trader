/**
 * MCX lot-size correctness after an IDB cache clear — LIVE backend payload.
 *
 * Asserts the real /api/instruments payload carries lot_size=100 for MCX
 * CRUDEOIL CE rows (the backend's _MCX_LOT_OVERRIDES). page.request is not
 * interceptable by page.route, so this cannot run behind the dead-proxy gate;
 * the backend override itself is covered by pytest. The page-level cache-clear
 * path is covered by derivatives_lots_smoke.spec.js (mocked).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin as loginAsAdminFixture } from './fixtures/auth.js';

const BASE = '';

async function login(page) {
  await loginAsAdminFixture(page);
}

/**
 * Clear the 'ramboq' IndexedDB so the schema version check triggers a
 * refetch. Runs in the browser context via page.evaluate.
 */
async function clearInstrumentsIDB(page) {
  await page.evaluate(() => new Promise((resolve, reject) => {
    const req = indexedDB.deleteDatabase('ramboq');
    req.onsuccess = () => resolve();
    req.onerror   = () => reject(req.error);
    req.onblocked = () => resolve(); // proceed even if other tabs block
  }));
}

test.describe('MCX lot-size correctness — live payload', () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  // ── Dimension 1+2: SSOT + Perf ───────────────────────────────────────────
  test('1-SSOT: CRUDEOIL CE lot_size=100 from fresh /api/instruments fetch', async ({ page }) => {
    // Navigate to any authenticated page first so the addInitScript fires
    // and the IDB context is available.
    await page.goto(`${BASE}/admin/derivatives`);
    await page.waitForLoadState('domcontentloaded');

    // Clear IndexedDB so the stale v5 cache is gone.
    await clearInstrumentsIDB(page);

    // Fetch the instruments list directly from the API (authenticated by
    // the same session cookie / auth header set by login above).
    // This tests the effective invariant: the API returns lot_size=100 for
    // CRUDEOIL CE rows. When the browser refetches after the IDB clear, it
    // gets exactly this payload.
    const start = Date.now();
    const resp = await page.request.get(`${BASE}/api/instruments`);
    expect(resp.ok(), `/api/instruments returned ${resp.status()}`).toBe(true);
    const elapsed = Date.now() - start;

    // Dimension 2: Perf — API must respond within 15 s (warm cache path).
    expect(elapsed, `instruments fetch took ${elapsed} ms, budget 15 000 ms`).toBeLessThan(15_000);

    const data = await resp.json();
    expect(Array.isArray(data.items), 'items is not an array').toBe(true);
    expect(data.items.length, 'instruments list is empty').toBeGreaterThan(0);

    // Filter to MCX CRUDEOIL CE rows.
    const crudeOilCE = data.items.filter(
      // Exact underlying: `startsWith('CRUDEOIL')` also matched CRUDEOILM (the mini, correctly lot 10).
      (it) => it.e === 'MCX' && it.t === 'CE' && it.u === 'CRUDEOIL',
    );
    expect(crudeOilCE.length, 'no MCX CRUDEOIL CE rows found — check backend _MCX_LOT_OVERRIDES or name field').toBeGreaterThan(0);

    for (const row of crudeOilCE) {
      expect(
        row.ls,
        `CRUDEOIL CE row ${row.s} has lot_size=${row.ls}, expected 100 (MCX override missed)`
      ).toBe(100);
    }
  });

  // ── Dimension 1 (mobile): same assertion on 393×851 viewport ─────────────
  test('1-SSOT mobile: CRUDEOIL CE lot_size=100 on mobile viewport', async ({ page }) => {
    await page.setViewportSize({ width: 393, height: 851 });
    await page.goto(`${BASE}/admin/derivatives`);
    await page.waitForLoadState('domcontentloaded');
    await clearInstrumentsIDB(page);

    const resp = await page.request.get(`${BASE}/api/instruments`);
    expect(resp.ok(), `/api/instruments returned ${resp.status()}`).toBe(true);

    const data = await resp.json();
    const crudeOilCE = data.items.filter(
      // Exact underlying: `startsWith('CRUDEOIL')` also matched CRUDEOILM (the mini, correctly lot 10).
      (it) => it.e === 'MCX' && it.t === 'CE' && it.u === 'CRUDEOIL',
    );
    expect(crudeOilCE.length, 'no MCX CRUDEOIL CE rows on mobile').toBeGreaterThan(0);
    for (const row of crudeOilCE) {
      expect(row.ls, `CRUDEOIL CE mobile lot_size=${row.ls}, expected 100`).toBe(100);
    }
  });
});
