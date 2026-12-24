/**
 * Winners + Losers grids on /pulse, on the mocked surface.
 *
 * Originally a live check on dev.ramboq.com (and a 35 s fixed wait for the poll).
 * Rewritten (2026-12-23) onto mockPulseSurface so it runs in the dead-proxy gate:
 *  1. Winners + Losers buckets render.
 *  2. Each bucket carries the 4 mover tabs (Underlying / L.Cap / M.Cap / S.Cap).
 *  3. Rows populate from the movers payload (winners and losers).
 *  4. Tab switching re-renders the selected tab's rows.
 *  5. The movers poll fetches again and the grid shows the NEW payload (a real
 *     condition wait on the poll response, not a sleep).
 *  6. The bucket labels read "Gainers" and "Losers" (MarketPulse.svelte renders the
 *     winners bucket as Gainers). The Show dropdown that used to list "Winners" and
 *     "Losers" was removed from /pulse ("Chrome row retired"), so the assertion is
 *     on the bucket labels that replaced it.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';

const mover = (tradingsymbol, changePct, lastPrice) => ({
  tradingsymbol,
  exchange: 'NSE',
  last_price: lastPrice,
  previous_close: +(lastPrice / (1 + changePct / 100)).toFixed(2),
  change_pct: changePct,
  peak_pct: changePct,
  sticky: false,
});

const WINNERS = [
  mover('NIFTY 50', 1.8, 25100),
  mover('RELIANCE', 3.2, 3300),
  mover('LUPIN', 4.1, 2050),
  mover('ANGELONE', 5.2, 2600),
];
const LOSERS = [
  mover('NIFTY BANK', -2.1, 55000),
  mover('SBIN', -3.4, 800),
];
// Second poll payload: a new top underlying winner (NIFTY IT), so the refresh is observable.
// NIFTY 50 stays in it, so the Underlying tab is never empty between polls.
const WINNERS_AFTER_POLL = [...WINNERS, mover('NIFTY IT', 6.5, 40000)];

/** Read the symbol and Chg % text of each row in a bucket grid. */
async function rowTexts(page, bucketClass) {
  // Every .ag-row in the bucket: the symbol sits in the pinned-left container, the figures in centre.
  return page.locator(`.${bucketClass} .ag-row`).evaluateAll((rows) =>
    rows.map((r) => Array.from(r.querySelectorAll('.ag-cell')).map((c) => (c.textContent || '').trim()).filter(Boolean).join(' | ')));
}

test.describe('/pulse Winners + Losers grids', () => {
  test('data populates, tabs switch, poll refreshes, bucket labels correct', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await loginAsAdmin(page);
    await mockPulseSurface(page, { movers: [...WINNERS, ...LOSERS], rows: [] });

    let moversCalls = 0;
    await page.route('**/api/watchlist/movers', (route) => {
      moversCalls += 1;
      const movers = moversCalls === 1 ? [...WINNERS, ...LOSERS] : [...WINNERS_AFTER_POLL, ...LOSERS];
      return route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ movers, threshold_pct: 1.5, session_date: new Date().toISOString().slice(0, 10), captured_at: null }),
      });
    });

    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    // 1. Both buckets render.
    await expect(page.locator('.mp-bucket-winners').first()).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.mp-bucket-losers').first()).toBeVisible({ timeout: 20_000 });

    // 2. Four tabs per bucket.
    const winTabs = page.locator('.mp-bucket-winners [role="tab"]');
    const loseTabs = page.locator('.mp-bucket-losers [role="tab"]');
    await expect(winTabs).toHaveCount(4, { timeout: 5_000 });
    await expect(loseTabs).toHaveCount(4, { timeout: 5_000 });
    const winTabTexts = (await winTabs.allTextContents()).map((t) => t.trim());
    const loseTabTexts = (await loseTabs.allTextContents()).map((t) => t.trim());
    for (const label of ['Underlying', 'L.Cap', 'M.Cap', 'S.Cap']) {
      expect(winTabTexts.some((t) => t.includes(label)), `Winners missing tab "${label}"`).toBe(true);
      expect(loseTabTexts.some((t) => t.includes(label)), `Losers missing tab "${label}"`).toBe(true);
    }

    // 3. Rows populate from the payload (Underlying tab holds NIFTY 50 / NIFTY BANK).
    await expect(page.locator('.mp-bucket-winners .ag-row').first()).toBeVisible({ timeout: 20_000 });
    const initialWin = await rowTexts(page, 'mp-bucket-winners');
    const initialLose = await rowTexts(page, 'mp-bucket-losers');
    expect(initialWin.join(' ')).toContain('NIFTY 50');
    expect(initialLose.join(' ')).toContain('NIFTY BANK');

    // 4. Tab switching: L.Cap shows RELIANCE, then back to Underlying.
    await winTabs.filter({ hasText: 'L.Cap' }).click();
    await expect.poll(async () => (await rowTexts(page, 'mp-bucket-winners')).join(' '), { timeout: 10_000 })
      .toContain('RELIANCE');
    await winTabs.filter({ hasText: 'Underlying' }).click();
    await expect.poll(async () => (await rowTexts(page, 'mp-bucket-winners')).join(' '), { timeout: 10_000 })
      .toContain('NIFTY 50');

    // 5. Poll refresh: the second movers fetch carries NIFTY IT as the new top winner.
    await expect.poll(() => moversCalls, { timeout: 75_000, message: 'the movers poll must fire again' })
      .toBeGreaterThanOrEqual(2);
    await expect.poll(async () => (await rowTexts(page, 'mp-bucket-winners')).join(' '), { timeout: 10_000 })
      .toContain('NIFTY IT');

    // 6. Bucket labels read Gainers and Losers (the Show dropdown that listed them is gone).
    await expect(page.locator('.mp-bucket-winners .ch-title').first(), 'the Gainers bucket label').toContainText(/gainers/i);
    await expect(page.locator('.mp-bucket-losers .ch-title').first(), 'the Losers bucket label').toContainText(/losers/i);
  });
});
