// #30 group G — card headers never wrap onto a second row or push the page sideways; overflow stays inside the header.
// Opens /admin/health, /pulse and /dashboard with mocked APIs at the project's viewport (desktop + mobile-portrait).
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

async function probe(page) {
  return page.evaluate(() => {
    const hs = [...document.querySelectorAll('.card-header')].filter((h) => h.offsetParent && !h.closest('[hidden]'));
    return {
      n: hs.length,
      docOver: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      tall: hs.filter((h) => { const t = h.querySelector('.ch-title'); return t && h.getBoundingClientRect().height > t.getBoundingClientRect().height * 3 + 8; }).length,
      escaped: hs.filter((h) => h.getBoundingClientRect().right > document.documentElement.clientWidth + 1).length,
    };
  });
}

for (const [name, path] of [['health', '/admin/health'], ['pulse', '/pulse'], ['dashboard', '/dashboard']]) {
  test(`card headers stay one row inside the viewport: ${name}`, async ({ page }) => {
    await loginAsAdmin(page);
    if (name === 'health') {
      await mockMarketStatus(page);
      await page.route('**/api/admin/health', (r) => r.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ branch: 'dev', git_hash: 'abc1234', git_subject: 's', uptime: '1h', broker_accounts: [],
          cache: { key_count: 0, keys: [] }, db: {}, paper: {}, sim: {}, ticker: {}, persistence: { stores: {} } }) }));
    } else {
      await mockPulseEnv(page);
    }
    await page.goto(path, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.card-header').first()).toBeVisible({ timeout: 20_000 });
    const r = await probe(page);
    expect(r.n).toBeGreaterThan(0);
    expect(r.tall).toBe(0);
    expect(r.escaped).toBe(0);
    expect(r.docOver).toBeLessThanOrEqual(0);
  });
}
