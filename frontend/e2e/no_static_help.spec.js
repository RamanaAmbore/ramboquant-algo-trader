/**
 * no_static_help.spec.js — help sentences and count captions take no space of
 * their own: absent from the page until its InfoHint is opened. Mocked APIs,
 * fake designated session; desktop and mobile.
 */
import { test, expect } from '@playwright/test';

async function open(page, path) {
  const b64 = (o) => Buffer.from(JSON.stringify(o)).toString('base64url');
  const jwt = `${b64({ alg: 'none' })}.${b64({ sub: 'rambo', role: 'designated', exp: 4102444800 })}.x`;
  await page.addInitScript((t) => {
    sessionStorage.setItem('ramboq_token', t);
    sessionStorage.setItem('ramboq_user', JSON.stringify({ username: 'rambo', role: 'designated', display_name: 'Rambo' }));
  }, jwt);
  const { capsForRole } = await import('../src/lib/rbac.js');
  await page.route('**/api/**', (r) => {
    const url = r.request().url();
    const body = url.includes('/api/auth/whoami') ? { role: 'designated', caps: capsForRole('designated') }
      : /\/api\/(admin\/brokers|agents|research|sim\/|admin\/history)/.test(url) ? [] : {};
    return r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
  await page.goto(path, { waitUntil: 'domcontentloaded' });
}

/** Text is not on the page, shows after the trigger is clicked, and fits the viewport. */
async function behindHint(page, trigger, text) {
  await expect(trigger).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(text)).toHaveCount(0);
  await trigger.click();
  const pop = page.locator('.info-popout').filter({ hasText: text });
  await expect(pop).toBeVisible();
  const box = await pop.boundingBox();
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual((page.viewportSize()?.width ?? 0) + 1);
}

test('sandbox tab subtitle is behind the title hint', async ({ page }) => {
  await open(page, '/admin/execution?tab=replay');
  await behindHint(page, page.locator('.algo-title-group .info-btn'), 'historical data');
});

test('MCP settings how-to prose is behind the section hints', async ({ page }) => {
  await open(page, '/admin/mcp');
  await page.getByRole('tab', { name: 'Settings' }).click();
  await behindHint(page, page.locator('.lab-card h2', { hasText: 'Mint a confirm token' }).locator('.info-btn'),
    /refuse every request without a valid/);
});

test('shortcut cheat-sheet footnote is behind its header hint', async ({ page }) => {
  await open(page, '/admin/execution');
  await expect(page.locator('.algo-title-group')).toBeVisible({ timeout: 20_000 });
  await page.keyboard.press('Shift+?');
  await behindHint(page, page.locator('.sc-modal .info-btn'), /Letters are case-insensitive/);
});

test('NAV formula on /performance is behind the tab hint', async ({ page }) => {
  await open(page, '/performance');
  await behindHint(page, page.getByTestId('perf-nav-caption').locator('.info-btn'), /Open options MV is a market value/);
});
