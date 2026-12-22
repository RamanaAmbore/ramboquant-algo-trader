/**
 * Funds payload contract (LIVE, excluded from the gate).
 *
 * Moved from funds_available_cash.spec.js: this asserts the real /api/funds
 * payload's derived fields (available_cash = cash - option_premium,
 * available_funds = avail_margin) and the 5s broker-I/O budget. A mock would
 * only prove the fixture's own arithmetic.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 30_000;

test.describe('Funds payload contract (live)', () => {
  // -------------------------------------------------------------------------
  // 1 + 2 + 3 — SSOT + Perf + Stale:
  //   API payload drives the grid; derived fields present; budget within 5s.
  // -------------------------------------------------------------------------
  test('API payload has available_funds and available_cash within perf budget', async ({ page }) => {
    await loginAsAdmin(page);
    await page.goto(`/performance`, { waitUntil: 'domcontentloaded' });

    // Capture /api/funds response and measure round-trip time
    const t0 = Date.now();
    const fundsResp = await page.waitForResponse(
      r => r.url().includes('/api/funds') && r.status() === 200,
      { timeout: TIMEOUT },
    );
    const elapsed = Date.now() - t0;

    // Perf budget: response within 5s (broker I/O dominates; derived fields add ~0ms)
    expect(elapsed).toBeLessThan(5_000);

    const payload = await fundsResp.json().catch(() => null);
    expect(payload).toBeTruthy();
    expect(Array.isArray(payload?.rows)).toBe(true);
    expect(payload.rows.length).toBeGreaterThan(0);

    // Every non-TOTAL row must carry both derived fields
    const dataRows = payload.rows.filter(r => r.account !== 'TOTAL');
    for (const row of dataRows) {
      expect(typeof row.available_funds).toBe('number');
      expect(typeof row.available_cash).toBe('number');
      // SSOT: available_cash = cash − option_premium
      const expected_avail_cash = (row.cash ?? 0) - (row.option_premium ?? 0);
      expect(row.available_cash).toBeCloseTo(expected_avail_cash, 1);
      // SSOT: available_funds = avail_margin
      expect(row.available_funds).toBeCloseTo(row.avail_margin ?? 0, 1);
    }

    const totalRow = payload.rows.find(r => r.account === 'TOTAL');
    if (totalRow) {
      expect(typeof totalRow.available_funds).toBe('number');
      expect(typeof totalRow.available_cash).toBe('number');
    }
  });

  // -------------------------------------------------------------------------
  // 4 + 5 — Reusable + UX: abbreviated headers visible after switching to Funds tab
  // -------------------------------------------------------------------------
});
