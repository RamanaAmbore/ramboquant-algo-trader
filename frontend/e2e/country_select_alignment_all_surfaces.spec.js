/**
 * country_select_alignment_all_surfaces.spec.js — every host of the shared
 * CountrySelect keeps it at one width (3.6rem) and vertically aligned (equal
 * height, same centre) with its same-row neighbour controls, at phone and
 * desktop widths. All APIs mocked; no networkidle.
 *
 * Regression: `.country-select { flex: 0 0 3.6rem }` became the column height in
 * the Derivatives `.opt-field` (column flex), pushing the trigger 33px off the
 * row baseline.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockTicketEnv, TICKET_SYM } from './fixtures/ticketEnv.js';
import { positionsBody, optionRow } from './fixtures/derivMock.js';

const SURFACES = [
  { name: 'order ticket', url: `/orders?symbol=${TICKET_SYM}&exchange=NFO`, scope: '.oes-picker', need: 2, fill: true },
  { name: 'charts', url: '/charts', scope: '.cw-picker', need: 2, fill: 'wide' },
  { name: 'derivatives', url: '/admin/derivatives', scope: '.opt-picker', need: 2, fill: 'phone' },
  { name: 'pulse', url: '/pulse', scope: '.mp-head-acct', need: 1 },
  { name: 'performance', url: '/performance', scope: '.perf-ts-row', need: 1 },
  { name: 'history', url: '/admin/history', scope: '.hist-pickers', need: 1, tab: 'Tradebook' },
  { name: 'brokers', url: '/admin/brokers', scope: '.bf-field', need: 0 },
];

for (const width of [360, 1280]) {
  for (const s of SURFACES) {
    test(`${s.name}: country picker width + alignment at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await mockTicketEnv(page);
      await page.route(/\/api\/(?!accounts|quote|orders\/preflight|admin\/execution\/mode)/, (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
      // later routes win: book rows so Pulse/Performance render their account pickers
      await page.route('**/api/positions**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody([optionRow()])) }));
      await page.route('**/api/auth/whoami**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ role: 'admin', caps: ['view_audit', 'manage_brokers'] }) }));
      await loginAsAdmin(page);
      await page.goto(s.url, { waitUntil: 'domcontentloaded' });
      const cs = page.locator('[data-testid=country-select]').first();
      if (s.tab) await page.locator('[role="tab"]').filter({ hasText: s.tab }).click();
      if (s.name === 'brokers') {
        const nb = page.getByRole('button', { name: /new account/i }).first();
        if (await nb.isEnabled({ timeout: 5_000 }).catch(() => false)) await nb.click();
      }
      await expect(cs).toBeVisible({ timeout: 30_000 });
      const m = await page.evaluate(({ scope, rem }) => {
        const c = document.querySelector('[data-testid=country-select]');
        const trig = c.querySelector('.rbq-select-trigger');
        const rect = (e) => { const b = e.getBoundingClientRect(); return { w: b.width, h: b.height, cy: b.top + b.height / 2 }; };
        const me = rect(trig);
        const root = (scope && c.closest(scope)) || (scope && c.parentElement.closest(scope)) || c.parentElement;
        const sel = '.rbq-select-trigger, .rbq-multi-trigger, input.ssi-input, input[type=text]';
        const sibs = [...root.querySelectorAll(sel)].filter((e) => !c.contains(e)).map(rect)
          .filter((r) => r.w > 0 && Math.abs(r.cy - me.cy) < 30);
        return { me, sibs, rem };
      }, { scope: s.scope, rem: parseFloat(await page.evaluate(() => getComputedStyle(document.documentElement).fontSize)) });
      expect(Math.abs(m.me.w - 3.6 * m.rem)).toBeLessThanOrEqual(1);
      for (const o of m.sibs) {
        expect(Math.abs(o.h - m.me.h)).toBeLessThanOrEqual(1);
        expect(Math.abs(o.cy - m.me.cy)).toBeLessThanOrEqual(1);
      }
      // Space freed by the narrow country picker is reused: controls + gaps span the row.
      if (s.fill === true || (s.fill === 'phone' && width < 900) || (s.fill === 'wide' && width < 900)) {
        const g = await page.evaluate((scope) => {
          const row = document.querySelector(`${scope}:has([data-testid=country-select])`);
          const cs = getComputedStyle(row);
          const inner = row.getBoundingClientRect().right - parseFloat(cs.paddingRight) - parseFloat(cs.borderRightWidth);
          const kids = [...row.children].filter((k) => k.getBoundingClientRect().width > 0 && getComputedStyle(k).position !== 'absolute');
          const last = Math.max(...kids.map((k) => k.getBoundingClientRect().right));
          return { inner, last, n: kids.length };
        }, s.scope);
        expect(Math.abs(g.inner - g.last), `${s.name}@${width} unused row gap`).toBeLessThanOrEqual(2);
      }
      if (s.need) console.log(`${s.name}@${width} siblings compared: ${m.sibs.length}`);
    });
  }
}
