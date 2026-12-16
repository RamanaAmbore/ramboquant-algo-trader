/**
 * order_ticket_picker_row_alignment.spec.js — the ticket's picker row
 * (Country · Account · Exchange · Symbol) shares one height and one vertical
 * centre at phone and desktop widths. All APIs mocked.
 */
import { test, expect } from '@playwright/test';
import { openOrdersTicket } from './fixtures/ticketEnv.js';

for (const width of [360, 1280]) {
  test(`picker row controls share height and vertical centre at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await openOrdersTicket(page);
    const rects = await page.evaluate(() => {
      const row = document.querySelector('.oes-picker');
      const q = (sel) => row.querySelector(sel);
      const r = (el) => { const b = el.getBoundingClientRect(); return { top: b.top, h: b.height, cy: b.top + b.height / 2, left: b.left, right: b.right }; };
      return {
        row: r(row),
        country: r(q('.oes-country-pick .rbq-select-trigger')),
        account: r(q('.oes-account-pick .rbq-select-trigger, .oes-account-single')),
        exch: r(q('.oes-exch-filter .rbq-select-trigger')),
        sym: r(q('.oes-sym-pick .ssi-input')),
      };
    });
    const ctl = [rects.country, rects.account, rects.exch, rects.sym];
    for (const c of ctl) {
      expect(Math.abs(c.h - rects.country.h)).toBeLessThanOrEqual(1);
      expect(Math.abs(c.cy - rects.country.cy)).toBeLessThanOrEqual(1);
    }
    // consistent gaps, no overflow past the row
    const gaps = ctl.slice(1).map((c, i) => c.left - ctl[i].right);
    for (const g of gaps) expect(Math.abs(g - gaps[0])).toBeLessThanOrEqual(1);
    expect(rects.sym.right).toBeLessThanOrEqual(rects.row.right + 1);
    expect(rects.sym.right - rects.sym.left).toBeGreaterThan(60);
  });
}

// ChartWorkspace host: country trigger rides the same toolbar height as its row siblings.
for (const width of [360, 1280]) {
  test(`chart picker: country trigger matches sibling height/centre at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
    await page.goto('/charts', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.cw-picker [data-testid=country-select]', { timeout: 30_000 });
    const m = await page.evaluate(() => {
      const p = document.querySelector('.cw-picker');
      const r = (el) => { const b = el.getBoundingClientRect(); return { h: b.height, cy: b.top + b.height / 2 }; };
      return { c: r(p.querySelector('[data-testid=country-select] .rbq-select-trigger')), s: r(p.querySelector('.ssi-input')), t: r(p.querySelector('.cw-type-wrap .rbq-select-trigger')) };
    });
    for (const o of [m.s, m.t]) {
      expect(Math.abs(o.h - m.c.h)).toBeLessThanOrEqual(1);
      expect(Math.abs(o.cy - m.c.cy)).toBeLessThanOrEqual(1);
    }
  });
}
