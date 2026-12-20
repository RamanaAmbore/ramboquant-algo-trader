// The page-header clock on /admin/derivatives (and 7 other pages) was
// previously bound via {clientTimestamp()} which captured the string at
// first render and stayed frozen. Replaced with a reactive {$nowStamp}
// store ticked by a shared 60s setInterval. Verify the displayed
// timestamp updates over time.
//
// Deterministic inputs: auth + data come from the cached token and mocks
// instead of a live form login (which rate-limits with 429). A fake clock was
// tried and rejected: installing it before load stalls the app's startup timers.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi } from './fixtures/derivMock.js';

test.setTimeout(120000);

test('/admin/derivatives page-header timestamp ticks forward', async ({ page }) => {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page);
  await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });

  const ts = page.locator('.ats-now').first();
  await ts.waitFor({ timeout: 15000 });
  const initial = (await ts.textContent())?.trim() || '';
  expect(initial).toMatch(/IST.*EST|IST.*EDT/);

  // Store ticks every 60s. Wait ~70s so even a worst-case minute-edge
  // start sees one tick.
  await page.waitForTimeout(70000);

  await expect.poll(async () => ((await ts.textContent()) || '').trim(), { timeout: 10_000 }).not.toBe(initial);
  const after = (await ts.textContent())?.trim() || '';
  console.log(`[/admin/derivatives] initial="${initial}" after="${after}"`);
});
