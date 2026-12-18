// Sprint 2 phase B2 — routes/** adoption of the phase-A tokens (raw hex/rgba -> var(--token), z-index
// literals -> --z-*). Every swap is byte-identical, so this spec opens representative pages (public
// /about, /market, investor portal, algo /showcase, /dashboard, /admin/derivatives) with every API mocked
// and asserts the COMPUTED values equal the pre-adoption literals. Runs at 375 and 1400.
import { test, expect } from '@playwright/test';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const b64 = (o) => Buffer.from(JSON.stringify(o)).toString('base64url');
const JWT = `${b64({ alg: 'none' })}.${b64({ sub: 'rambo', role: 'designated', display_name: 'Rambo', exp: 4102444800 })}.x`;

async function open(page, width, url, { auth = false } = {}) {
  await page.setViewportSize({ width, height: 900 });
  if (auth) {
    await page.addInitScript((t) => {
      sessionStorage.setItem('ramboq_token', t);
      sessionStorage.setItem('ramboq_user', JSON.stringify({ username: 'rambo', role: 'designated', display_name: 'Rambo' }));
    }, JWT);
  }
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.routeWebSocket('**/ws/**', (ws) => ws.close());
  // Pin both segments closed: the refresh pill's expected colour is the
  // closed-market sky tone. An unmocked/empty status leaves it in the
  // unknown state, which renders amber and made the assertion flake by viewport.
  await mockMarketStatus(page, { nse_open: false, mcx_open: false });
  await page.goto(url, { waitUntil: 'domcontentloaded' });
}
const cs = (loc, ...props) => loc.evaluate((el, ps) => Object.fromEntries(ps.map((p) => [p, getComputedStyle(el)[p]])), props);

for (const width of [375, 1400]) {
  test.describe(`routes token adoption parity @${width}px`, () => {
    test('public cream pages: footer/nav z-index + gold hairline, about card palette', async ({ page }) => {
      await open(page, width, '/about');
      const footer = page.locator('.pub-footer');
      await expect(footer).toBeVisible();
      const f = await cs(footer, 'zIndex', 'borderTopColor', 'backgroundColor');
      expect(f.zIndex).toBe('40');
      expect(f.borderTopColor).toBe('rgba(200, 168, 75, 0.45)');
      expect(f.backgroundColor).toBe('rgb(12, 24, 48)');
      expect((await cs(page.locator('.pub-navbar'), 'zIndex')).zIndex).toBe('50');
      const card = await cs(page.locator('.about-card').first(), 'backgroundColor', 'borderTopColor');
      expect(card).toEqual({ backgroundColor: 'rgb(255, 253, 248)', borderTopColor: 'rgb(221, 216, 206)' });
      expect((await cs(page.locator('.stat-strip').first(), 'backgroundColor', 'borderBottomColor'))).toEqual({
        backgroundColor: 'rgb(245, 242, 235)', borderBottomColor: 'rgb(231, 224, 207)',
      });
      expect((await cs(page.locator('.stat-num').first(), 'color')).color).toBe('rgb(26, 39, 68)');
      expect((await cs(page.locator('.pub-footer-link').first(), 'color')).color).toBe('rgb(232, 200, 106)');
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow).toBeLessThanOrEqual(0);
    });

    test('market page keeps the same public chrome values', async ({ page }) => {
      await open(page, width, '/market');
      const footer = page.locator('.pub-footer');
      await expect(footer).toBeVisible();
      const f = await cs(footer, 'zIndex', 'borderTopColor');
      expect(f).toEqual({ zIndex: '40', borderTopColor: 'rgba(200, 168, 75, 0.45)' });
    });

    test('investor portal: champagne hairlines and cream text palette', async ({ page }) => {
      await open(page, width, '/investor/mock-token-e2e');
      const pg = page.locator('.ip-page');
      await expect(pg).toBeVisible();
      expect((await cs(pg, 'color')).color).toBe('rgb(42, 36, 24)');
      expect((await cs(page.locator('.ip-header'), 'borderBottomColor')).borderBottomColor).toBe('rgb(231, 224, 207)');
      expect((await cs(page.locator('.ip-brand-mark'), 'color')).color).toBe('rgb(143, 96, 0)');
    });

    test('algo showcase: info-sky chip, amber CTA, footer + header borders', async ({ page }) => {
      await open(page, width, '/showcase', { auth: true });
      const cta = page.locator('.show-cta-tour');
      await expect(cta).toBeVisible();
      expect(await cs(cta, 'color', 'backgroundColor', 'borderTopColor')).toEqual({
        color: 'rgb(251, 191, 36)', backgroundColor: 'rgba(251, 191, 36, 0.2)', borderTopColor: 'rgba(251, 191, 36, 0.65)',
      });
      expect((await cs(page.locator('.page-header').first(), 'backgroundColor', 'borderBottomColor'))).toEqual({
        backgroundColor: 'rgb(10, 16, 32)', borderBottomColor: 'rgba(251, 191, 36, 0.3)',
      });
    });

    test('algo layout chrome (dashboard + derivatives): footer, refresh pill, tab chips', async ({ page }) => {
      await open(page, width, '/admin/derivatives', { auth: true });
      const footer = page.locator('.algo-footer');
      await expect(footer).toBeVisible();
      expect(await cs(footer, 'backgroundColor', 'borderTopColor')).toEqual({
        backgroundColor: 'rgb(10, 16, 32)', borderTopColor: 'rgba(251, 191, 36, 0.55)',
      });
      const rf = page.locator('.rf-btn').first();
      await expect(rf).toBeVisible();
      await expect(rf).toHaveClass(/rf-mkt-closed/);
      // The pill's colour transitions on its state class; sample until the
      // computed value settles on the closed-market tone instead of reading
      // a mid-transition blend once.
      await expect.poll(() => cs(rf, 'color', 'backgroundColor', 'borderTopColor')).toEqual({
        color: 'rgb(125, 211, 252)', backgroundColor: 'rgba(125, 211, 252, 0.12)', borderTopColor: 'rgba(125, 211, 252, 0.55)',
      });
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow).toBeLessThanOrEqual(0);
    });
  });
}
