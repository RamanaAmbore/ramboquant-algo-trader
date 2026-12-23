// #30 Sprint A — CardHeader draws its `.ch-sep` divider only when the middle zone has content.
// Mount point: the unlinked /ui-primitives route (no auth, no API; every /api call answered with {}).
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';

async function open(page) {
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/ui-primitives', { waitUntil: 'domcontentloaded' });
  await expect(page.getByTestId('dark')).toBeVisible();
}

test.describe('CardHeader separator (#30)', () => {
  test('title-only and empty-middle headers have no .ch-sep; real middle content has one', async ({ page }) => {
    await open(page);
    const dark = page.getByTestId('dark');
    await expect(dark.getByTestId('ch-title-only').locator('.ch-title')).toHaveText('Title only');
    await expect(dark.getByTestId('ch-title-only').locator('.ch-sep')).toHaveCount(0);
    await expect(dark.getByTestId('ch-empty-middle').locator('.ch-title')).toHaveText('Empty middle');
    await expect(dark.getByTestId('ch-empty-middle').locator('.ch-sep')).toHaveCount(0);
    await expect(dark.getByTestId('ch-real-middle').locator('.ch-middle .up-mid')).toHaveText('tabs');
    await expect(dark.getByTestId('ch-real-middle').locator('.ch-sep')).toHaveCount(1);
  });

  test('a conditional middle gets the bar only while its content is rendered (OrderBook-style)', async ({ page }) => {
    await open(page);
    const wrap = page.getByTestId('dark').getByTestId('ch-cond-middle');
    await expect(wrap.locator('.ch-sep')).toHaveCount(0);
    await wrap.getByTestId('ch-toggle').click();
    await expect(wrap.locator('.ch-sep')).toHaveCount(1);
    await wrap.getByTestId('ch-toggle').click();
    await expect(wrap.locator('.ch-sep')).toHaveCount(0);
  });

  test('no horizontal overflow of the header demos on a phone width', async ({ page }) => {
    await open(page);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });

  test('CardControls cluster follows the established order: refresh, search, download, fullscreen; right-aligned', async ({ page }) => {
    await open(page);
    const hdr = page.getByTestId('dark').getByTestId('ch-controls').locator('.card-header');
    await expect(hdr.locator('.ch-right button[title="Expand to fullscreen"]')).toBeVisible();
    const order = await hdr.evaluate((h) => {
      const right = h.querySelector('.ch-right');
      const x = (sel) => right.querySelector(sel)?.getBoundingClientRect().x ?? -1;
      return {
        refresh: x('[aria-label*="efresh" i]'), search: x('[aria-label*="Filter" i]'),
        full: x('[title="Expand to fullscreen"]'), dl: x('[aria-label*="Download" i]'),
        rightEdge: right.getBoundingClientRect().right, hdrRight: h.getBoundingClientRect().right,
      };
    });
    expect(order.refresh).toBeGreaterThan(-1);
    expect(order.search).toBeGreaterThan(order.refresh);
    expect(order.dl).toBeGreaterThan(order.search);
    expect(order.full).toBeGreaterThan(order.dl);
    expect(order.hdrRight - order.rightEdge).toBeLessThanOrEqual(1);
  });

  test('EquityCurve and MultiPriceChart heads are shared CardHeaders (title left, value / scale toggle right)', async ({ page }) => {
    await open(page);
    const wrap = page.getByTestId('dark').getByTestId('chart-headers');
    const eq = wrap.locator('.eq-shell .card-header');
    await expect(eq.locator('.ch-title')).toHaveText('Equity demo');
    await expect(eq.locator('.ch-right .eq-final')).toContainText('₹');
    const mpc = wrap.locator('.mpc-shell .card-header');
    await expect(mpc.locator('.ch-title')).toHaveText('Legs demo');
    await expect(mpc.locator('.ch-right .mpc-yscale-btn')).toHaveCount(2);
    await expect(wrap.locator('.ch-sep')).toHaveCount(0);
    await expect(wrap.locator('.eq-header, .mpc-header')).toHaveCount(0);
  });

  test('stale guard: the derivatives summary cards no longer pass an empty middle snippet', () => {
    const src = readFileSync(new URL('../src/routes/(algo)/admin/derivatives/StrategySummaryCards.svelte', import.meta.url), 'utf8');
    expect(src).not.toMatch(/\{#snippet middle\(\)\}\s*\{\/snippet\}/);
  });
});
