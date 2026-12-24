// #30 — MarketPulse bucket headers use the shared CardHeader title prop; the per-bucket tint is the
// --ch-title-color token on the bucket wrapper (no literal rgba, no hand-rolled label span).
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

async function open(page) {
  await loginAsAdmin(page);
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.mp-bucket-positions .card-header')).toBeVisible({ timeout: 30_000 });
}

test.describe('MarketPulse bucket headers (#30)', () => {
  test('Positions and Holdings headers: one .ch-title, tinted per bucket, shared controls on the right, no hand-rolled label', async ({ page }) => {
    await open(page);
    for (const [bucket, text] of [['positions', 'Positions'], ['holdings', 'Holdings']]) {
      const hdr = page.locator(`.mp-bucket-${bucket} .card-header`);
      await expect(hdr.locator('.ch-title')).toHaveText(text);
      await expect(hdr.locator('.ch-title')).toHaveCount(1);
      await expect(hdr.locator('.mp-bucket-label')).toHaveCount(0);
      const m = await hdr.evaluate((h) => {
        const t = h.querySelector('.ch-title');
        const r = h.querySelector('.ch-right');
        const cs = getComputedStyle(t);
        return { color: cs.color, bar: cs.borderLeftColor, titleX: t.getBoundingClientRect().x, rightX: r.getBoundingClientRect().x,
          hdrH: h.getBoundingClientRect().height, wrap: h.scrollWidth > h.clientWidth + 1 && getComputedStyle(h).flexWrap !== 'nowrap' };
      });
      expect(m.bar).toBe(m.color);
      expect(m.color).not.toBe('rgb(255, 255, 255)'); // not the neutral slate: bucket tint applied
      expect(m.rightX).toBeGreaterThan(m.titleX);
      expect(m.hdrH).toBeLessThan(48); // one line, never wrapped (mobile 360px as well as desktop)
    }
    const tints = await page.evaluate(() => ['positions', 'holdings'].map((b) =>
      getComputedStyle(document.querySelector(`.mp-bucket-${b} .ch-title`)).color));
    expect(tints[0]).not.toBe(tints[1]);
  });

  test('no horizontal page overflow with the bucket headers mounted', async ({ page }) => {
    await open(page);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });
});
