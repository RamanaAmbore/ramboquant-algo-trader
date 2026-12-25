// #30 groups J + H — header surface chrome comes from app.css tokens (cyan/gold washes and lines), and the
// MarketPulse head separator shares CardHeader's divider colour. Opens /ui-primitives (modal header) and /pulse with mocked APIs.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

test('modal header wash and line resolve from the shared tokens', async ({ page }) => {
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/ui-primitives', { waitUntil: 'domcontentloaded' });
  await page.getByTestId('dark').getByTestId('open-agentfire').click();
  const hdr = page.locator('.afm-modal .card-header.canonical-modal-header');
  await expect(hdr).toBeVisible();
  const r = await hdr.evaluate((h) => {
    const cs = getComputedStyle(h), b = getComputedStyle(document.body);
    return { bg: cs.backgroundImage, bb: cs.borderBottomColor, bw: cs.borderBottomWidth,
      tok: ['--ch-wash-cyan', '--ch-line-cyan', '--ch-wash-gold', '--ch-line-gold'].map((k) => b.getPropertyValue(k).trim() || document.documentElement.style.getPropertyValue(k)) };
  });
  expect(r.bg).toContain('rgba(34, 211, 238');
  expect(r.bw).toBe('1px');
  expect(r.bb).toBe('rgba(34, 211, 238, 0.18)');
  const root = await page.evaluate(() => ['--ch-wash-cyan', '--ch-line-gold'].map((k) => getComputedStyle(document.documentElement).getPropertyValue(k).trim()));
  for (const v of root) expect(v.length).toBeGreaterThan(10);
});

test('Pulse header separators share the CardHeader divider colour', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.mp-bucket-positions .card-header').first()).toBeVisible({ timeout: 20_000 });
  const cols = await page.evaluate(() => {
    const div = getComputedStyle(document.body).getPropertyValue('--card-divider').trim();
    const seps = [...document.querySelectorAll('.mp-head-sep')].map((e) => getComputedStyle(e).backgroundColor);
    const borders = [...document.querySelectorAll('.mp-bucket-positions .card-header')].map((e) => getComputedStyle(e).borderBottomColor);
    return { div, seps, borders };
  });
  expect(cols.borders.length).toBeGreaterThan(0);
  for (const b of cols.borders) expect(b).toBe('rgba(126, 151, 184, 0.4)');
  for (const s of cols.seps) expect(s).toBe('rgba(126, 151, 184, 0.4)');
});
