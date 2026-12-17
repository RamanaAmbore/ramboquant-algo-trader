// Sprint 2 phase B2 — primitives adopted in routes/**: Notice (simulator iterations error banner),
// global .pos/.neg (strategies table P&L cells), --fs-* scale (public pages), --z-* ladder.
// Every API is mocked; runs at 375 and 1400.
import { test, expect } from '@playwright/test';

const b64 = (o) => Buffer.from(JSON.stringify(o)).toString('base64url');
const JWT = `${b64({ alg: 'none' })}.${b64({ sub: 'rambo', role: 'designated', display_name: 'Rambo', exp: 4102444800 })}.x`;

async function open(page, width, url, { auth = false, routes = [] } = {}) {
  await page.setViewportSize({ width, height: 900 });
  if (auth) {
    await page.addInitScript((t) => {
      sessionStorage.setItem('ramboq_token', t);
      sessionStorage.setItem('ramboq_user', JSON.stringify({ username: 'rambo', role: 'designated', display_name: 'Rambo' }));
    }, JWT);
  }
  // Playwright runs the LAST-registered matching route first: register the catch-all, then the specifics.
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  for (const [pat, status, body] of routes) {
    await page.route(pat, (r) => r.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) }));
  }
  await page.routeWebSocket('**/ws/**', (ws) => ws.close());
  await page.goto(url, { waitUntil: 'domcontentloaded' });
}
const cs = (loc, ...props) => loc.evaluate((el, ps) => Object.fromEntries(ps.map((p) => [p, getComputedStyle(el)[p]])), props);
const noOverflow = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

for (const width of [375, 1400]) {
  test.describe(`routes primitives adoption @${width}px`, () => {
    test('simulator iterations: failed load renders the shared Notice (role=alert, error tone)', async ({ page }) => {
      await open(page, width, '/admin/simulator/iterations', {
        auth: true,
        routes: [['**/api/simulator/iterations*', 500, { detail: 'Failed to load iterations' }]],
      });
      const n = page.locator('.notice.notice-error');
      await expect(n).toBeVisible();
      await expect(n).toHaveAttribute('role', 'alert');
      expect((await cs(n, 'color')).color).toBe('rgb(254, 202, 202)');
      await expect(page.locator('.err-banner')).toHaveCount(0);
      expect(await noOverflow(page)).toBeLessThanOrEqual(0);
    });

    test('admin tokens: the create form uses the shared Switch (role=switch) for Active', async ({ page }) => {
      await open(page, width, '/admin/tokens', { auth: true, routes: [['**/api/admin/grammar/tokens*', 200, []]] });
      await page.getByRole('button', { name: '+ New token' }).click();
      const sw = page.getByRole('switch', { name: 'Active' });
      await expect(sw).toHaveCount(1);
      await expect(sw).toBeChecked();
      await sw.evaluate((el) => el.click());
      await expect(sw).not.toBeChecked();
      expect(await noOverflow(page)).toBeLessThanOrEqual(0);
    });

    test('strategies: slug/number cells keep the monospace stack now sourced from --font-numeric', async ({ page }) => {
      await open(page, width, '/strategies', {
        auth: true,
        routes: [['**/api/strategies/*', 200, { rows: [
          { id: 1, slug: 'alpha', name: 'Alpha', owner_username: 'rambo', is_active: true, open_order_count: 1, closed_order_count: 2, realised_pnl: 1, unrealised_pnl: 2 },
        ] }]],
      });
      const cell = page.locator('.strat-table td.td-slug').first();
      await expect(cell).toBeVisible();
      expect((await cs(cell, 'fontFamily')).fontFamily).toBe('ui-monospace, SFMono-Regular, Menlo, Consolas, monospace');
    });

    test('admin metrics: table numbers render through the shared fmtNum (en-IN grouping, 2dp, dash)', async ({ page }) => {
      await open(page, width, '/admin/metrics', {
        auth: true,
        routes: [['**/api/admin/code-metrics/?*', 200, { total: 1, rows: [
          { release_tag: 'v1', git_sha: 'abcdef1234', captured_at: '2026-12-01T10:00:00Z', backend_loc: 1234567, backend_complexity_avg: 3.14159, backend_complexity_max: null },
        ] }]],
      });
      const row = page.locator('tbody tr').first();
      await expect(row).toBeVisible();
      const cells = row.locator('td.algo-table-num');
      await expect(cells.nth(0)).toHaveText('12,34,567');
      await expect(cells.nth(1)).toHaveText('3.14');
      await expect(cells.nth(2)).toHaveText('—');
    });

    test('algo layout: chase-drawer close gets a 44px tap area on coarse pointers only; footer brand flips at 640', async ({ page }) => {
      await open(page, width, '/showcase', { auth: true });
      const close = page.locator('.chd-close');
      await expect(close).toHaveCount(1);
      const noHover = await page.evaluate(() => matchMedia('(hover: none)').matches);
      const after = await close.evaluate((el) => { const c = getComputedStyle(el, '::after'); return { w: c.width, h: c.height, content: c.content }; });
      if (noHover) {
        expect(after.w).toBe('44px');
        expect(after.h).toBe('44px');
      } else {
        expect(after.content === 'none' || after.content === 'normal').toBe(true);
      }
      // the 640px canonical phone cut: the short brand shows at <=640, the full one above
      const short = page.locator('.algo-brand-short').first();
      if (await short.count()) {
        const disp = await short.evaluate((el) => getComputedStyle(el).display);
        expect(disp === 'none').toBe(width > 640);
      }
    });

    test('algo layout: close glyphs come from CloseIcon with unchanged geometry', async ({ page }) => {
      await open(page, width, '/showcase', { auth: true });
      const drawerSvg = page.locator('.chd-close svg');
      await expect(drawerSvg).toHaveCount(1);
      expect(await drawerSvg.evaluate((el) => ({ w: el.getAttribute('width'), vb: el.getAttribute('viewBox'), d: el.querySelector('path').getAttribute('d'), sw: el.querySelector('path').getAttribute('stroke-width') })))
        .toEqual({ w: '14', vb: '0 0 14 14', d: 'M2 2l10 10M12 2L2 12', sw: '1.8' });
      const burger = page.locator('.algo-hamburger');
      if (await burger.isVisible()) {
        await burger.click();
        const svg = burger.locator('svg');
        await expect(svg.locator('path')).toHaveAttribute('d', 'M6 18L18 6M6 6l12 12');
        expect((await svg.evaluate((el) => getComputedStyle(el).width))).toBe('20px');
      }
    });

    test('strategies: P&L cells use the global .pos/.neg colours', async ({ page }) => {
      await open(page, width, '/strategies', {
        auth: true,
        routes: [['**/api/strategies/*', 200, { rows: [
          { id: 1, slug: 'alpha', name: 'Alpha', owner_username: 'rambo', is_active: true, open_order_count: 1, closed_order_count: 2, realised_pnl: 1200, unrealised_pnl: -340 },
        ] }]],
      });
      const pos = page.locator('td.algo-table-num.pos').first();
      const neg = page.locator('td.algo-table-num.neg').first();
      await expect(pos).toBeVisible();
      await expect(neg).toBeVisible();
      expect((await cs(pos, 'color')).color).toBe('rgb(74, 222, 128)');
      expect((await cs(neg, 'color')).color).toBe('rgb(248, 113, 113)');
      expect(await noOverflow(page)).toBeLessThanOrEqual(0);
    });

    test('public market: tab font-size and chrome z-index come from --fs-* / --z-* tokens with unchanged values', async ({ page }) => {
      await open(page, width, '/market');
      const tab = page.locator('.market-tab').first();
      await expect(tab).toBeVisible();
      expect((await cs(tab, 'fontSize')).fontSize).toBe('13.6px');
      expect((await cs(page.locator('.pub-footer'), 'zIndex')).zIndex).toBe('40');
      expect((await cs(page.locator('.pub-navbar'), 'zIndex')).zIndex).toBe('50');
      expect(await noOverflow(page)).toBeLessThanOrEqual(0);
    });

    test('algo layout: sub-chrome z-index ladder resolves to the old literals', async ({ page }) => {
      await open(page, width, '/showcase', { auth: true });
      const header = page.locator('.page-header').first();
      await expect(header).toBeVisible();
      expect((await cs(header, 'zIndex')).zIndex).toBe('45');
      expect((await cs(page.locator('.algo-footer'), 'zIndex')).zIndex).toBe('40');
      // showcase accent colours come from tokens now; the card accent must still resolve to a real hex colour
      const accent = await page.locator('.show-card').first().evaluate((el) => getComputedStyle(el).getPropertyValue('--accent').trim());
      expect(accent).toMatch(/^#[0-9a-f]{6}$/i);
      const tagColor = (await cs(page.locator('.show-card-tag').first(), 'color')).color;
      expect(tagColor).toMatch(/^rgb\(/);
    });
  });
}
