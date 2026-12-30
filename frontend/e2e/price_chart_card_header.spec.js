// #30 — PriceChart's head is the shared CardHeader: symbol through the title prop, SPOT/mode chips left,
// status right, no hand-rolled .chart-header / .chart-symbol. Mount point: /ui-primitives (no auth, mocked /api).
import { test, expect } from '@playwright/test';

test.describe('PriceChart head uses CardHeader (#30)', () => {
  test('symbol is the .ch-title, chips follow it, status is pinned right, one line', async ({ page }) => {
    await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
    await page.goto('/ui-primitives', { waitUntil: 'domcontentloaded' });
    const demo = page.getByTestId('price-chart-demo');
    const hdr = demo.locator('.card-header');
    await expect(hdr).toBeVisible();
    await expect(hdr.locator('.ch-title')).toHaveText('NIFTY 50');
    await expect(hdr.locator('.ch-title')).toHaveCount(1);
    await expect(hdr.locator('.chart-tag-underlying')).toHaveText('SPOT');
    await expect(hdr.locator('.chart-mode-sim')).toHaveText('SIM');
    await hdr.locator('.ch-left .chart-status .info-btn').click();
    await expect(page.locator('.info-popout')).toContainText('2 ticks');
    await expect(demo.locator('.chart-header, .chart-symbol')).toHaveCount(0);
    await expect(hdr.locator('.ch-sep')).toHaveCount(0);
    const m = await hdr.evaluate((h) => {
      const t = h.querySelector('.ch-title');
      const cs = getComputedStyle(t);
      const chip = h.querySelector('.chart-tag').getBoundingClientRect();
      const st = h.querySelector('.chart-status').getBoundingClientRect();
      const hb = h.getBoundingClientRect();
      return { h: hb.height, tl: t.getBoundingClientRect().left, chipL: chip.left, stR: st.right, hR: hb.right,
        tt: cs.textTransform, color: cs.color, over: document.documentElement.scrollWidth - document.documentElement.clientWidth };
    });
    expect(m.h).toBeLessThan(40);
    expect(m.chipL).toBeGreaterThan(m.tl);
    expect(m.stR).toBeLessThanOrEqual(m.hR + 0.5);
    expect(m.tt).toBe('none');
    expect(m.color).toBe('rgb(125, 211, 252)'); // --c-sky
    expect(m.over).toBeLessThanOrEqual(0);
  });
});
