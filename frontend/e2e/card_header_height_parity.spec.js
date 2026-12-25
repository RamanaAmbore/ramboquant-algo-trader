// #30 group D — title-only card headers share one height floor and one stack gap (algo shell tokens
// --ch-min-height / --ch-stack-gap) instead of per-page patches. Opens /admin/health (title-only headers) with mocked APIs.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

test('title-only headers reach the shared height floor and use the shared bottom gap', async ({ page }) => {
  await loginAsAdmin(page);
  await mockMarketStatus(page);
  await page.route('**/api/admin/health', (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ branch: 'dev', git_hash: 'abc1234', git_subject: 's', uptime: '1h', broker_accounts: [],
      cache: { key_count: 0, keys: [] }, db: {}, paper: {}, sim: {}, ticker: {}, persistence: { stores: {} } }) }));
  await page.goto('/admin/health', { waitUntil: 'domcontentloaded' });
  const hdrs = page.locator('.health-grid .card-header');
  await expect(hdrs.first()).toBeVisible({ timeout: 20_000 });
  const m = await hdrs.evaluateAll((els) => {
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    const root = getComputedStyle(document.body);
    return { floor: parseFloat(root.getPropertyValue('--ch-min-height')) * rem, gap: parseFloat(root.getPropertyValue('--ch-stack-gap')) * rem,
      rows: els.map((e) => ({ h: e.getBoundingClientRect().height, mb: parseFloat(getComputedStyle(e).marginBottom) })) };
  });
  expect(m.floor).toBeGreaterThan(20);
  expect(m.rows.length).toBeGreaterThan(3);
  for (const r of m.rows) {
    expect(r.h).toBeGreaterThanOrEqual(m.floor - 0.5);
    expect(r.mb).toBeCloseTo(m.gap, 1);
  }
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(over).toBeLessThanOrEqual(0);
});
