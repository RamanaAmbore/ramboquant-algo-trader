// The Winners bucket dedupes a symbol held in multiple accounts (the operator
// reported a symbol appearing twice in the Smallcap winners tab). The mover feed
// deliberately repeats a smallcap symbol; the rendered S.Cap tab must show it once.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

test('Smallcap winners tab has no duplicate symbols', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  const mover = (sym, pct) => ({ tradingsymbol: sym, exchange: 'NSE', last_price: 1000, previous_close: 900,
    change_pct: pct, peak_pct: pct + 0.5, sticky: false });
  // ANGELONE and CAMS are Nifty Smallcap 100 members; ANGELONE is repeated.
  const movers = [mover('ANGELONE', 5.2), mover('ANGELONE', 5.2), mover('CAMS', 4.5)];
  await page.route('**/api/watchlist/movers', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ movers, threshold_pct: 1.5, session_date: new Date().toISOString().slice(0, 10), captured_at: null }),
  }));
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

  const winCard = page.locator('.mp-bucket-winners').first();
  await expect(winCard, 'winners bucket renders').toBeVisible({ timeout: 20_000 });
  await winCard.getByRole('tab', { name: 'S.Cap' }).click();
  await expect(winCard.getByRole('tab', { name: 'S.Cap' })).toHaveAttribute('aria-selected', 'true');

  const rows = winCard.locator('.ag-center-cols-container .ag-row');
  await expect(rows.first()).toBeAttached({ timeout: 15_000 });
  const syms = (await rows.locator('.ag-cell').first().allInnerTexts()).map((t) => t.trim()).filter(Boolean);
  expect(syms.length, 'smallcap rows render').toBeGreaterThan(0);
  expect(new Set(syms).size, `no duplicate symbols; got ${syms.join(', ')}`).toBe(syms.length);
});
