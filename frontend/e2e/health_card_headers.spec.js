// #30 sprint C — /admin/health card titles render through the shared CardHeader.
// Every API call is mocked; the page is opened and the rendered headers asserted.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const TITLES = ['Deployment', 'Broker Accounts', 'Database', 'Cache', 'Simulator', 'Paper Engine',
  'KiteTicker (live WebSocket)', 'Persistence refresh cycle', 'IPv6 Bindings'];
const CYCLE = { cycle: 'IN', now: '2026-12-28T08:45:00+05:30', days: [] };

async function open(page) {
  await loginAsAdmin(page);
  await mockMarketStatus(page);
  await page.route('**/api/admin/health', (r) => r.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      branch: 'dev', git_hash: 'abc1234', git_subject: 'subject', uptime: '1h',
      broker_accounts: [], cache: { key_count: 0, keys: [] }, db: {}, paper: {}, sim: {},
      ticker: {}, persistence: { stores: {} },
    }),
  }));
  await page.route((url) => url.pathname.startsWith('/api/admin/market-cycle'),
    (r) => r.fulfill({ json: CYCLE }));
  await page.goto('/admin/health', { waitUntil: 'domcontentloaded' });
}

test.describe('health page card headers (#30)', () => {
  test('every card title is a CardHeader with no divider bar and no horizontal overflow', async ({ page }) => {
    await open(page);
    const headers = page.locator('.health-grid .card-header .ch-title');
    await expect(headers.first()).toBeVisible();
    const got = await headers.allTextContents();
    for (const t of TITLES) expect(got.map((x) => x.trim())).toContain(t);
    await expect(page.locator('.health-grid .card-header .ch-sep')).toHaveCount(0);
    await expect(page.locator('.hcard-title')).toHaveCount(0);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });
});
