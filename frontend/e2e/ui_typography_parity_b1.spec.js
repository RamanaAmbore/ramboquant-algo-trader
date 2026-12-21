// ui_typography_parity_b1.spec.js — Sprint 2 phase B1 step 5 (typography / numbers).
// 1. Numeric surfaces gained `font-variant-numeric: tabular-nums` on their root class
//    (PerformancePage .perf-root, NavBreakdown .nav-bd-wrap, OrderCard .order-card,
//    RecordingsPanel .rec-card, PriceChart .price-chart) — asserted on the rendered public
//    /performance page with mocked APIs, source-guarded for the surfaces needing live data.
// 2. Literal `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace` font stacks that were
//    byte-identical to --font-numeric now reference the token (NavCard, MarketPulse, SymbolPanel,
//    InfoHint); the token still resolves to that exact stack, so computed font-family is unchanged.
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const STACK = 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
const src = (f) => readFileSync(new URL(`../src/lib/${f}`, import.meta.url), 'utf8');

test('--font-numeric still resolves to the stack the literals spelled out', async ({ page }) => {
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/ui-primitives', { waitUntil: 'domcontentloaded' });
  await expect(page.getByTestId('dark')).toBeVisible();
  const v = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--font-numeric').trim());
  expect(v).toBe(STACK);
  const probe = await page.evaluate(() => {
    const el = document.createElement('i');
    el.style.fontFamily = 'var(--font-numeric)';
    document.body.appendChild(el);
    const ff = getComputedStyle(el).fontFamily;
    el.remove();
    return ff;
  });
  expect(probe).toBe(STACK);
});

test('numeric surfaces carry tabular-nums (source guard) and no identical monospace literal remains', () => {
  for (const [file, root] of [
    ['PerformancePage.svelte', '.perf-root'], ['NavBreakdown.svelte', '.nav-bd-wrap'],
    ['order/OrderCard.svelte', '.order-card'], ['execution/RecordingsPanel.svelte', '.rec-card'],
    ['PriceChart.svelte', '.price-chart'],
  ]) {
    expect(src(file), file).toContain(`${root} { font-variant-numeric: tabular-nums; }`);
  }
  for (const f of ['NavCard.svelte', 'MarketPulse.svelte', 'marketPulse.css', 'SymbolPanel.svelte', 'InfoHint.svelte']) {
    expect(src(f), f).not.toContain(`font-family: ${STACK};`);
  }
});

test('/performance: PerformancePage root computes tabular-nums', async ({ page }) => {
  await mockMarketStatus(page, { nse_open: false, mcx_open: false });
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  const root = page.locator('.perf-root').first();
  await expect(root).toBeVisible({ timeout: 20_000 });
  expect(await root.evaluate((el) => getComputedStyle(el).fontVariantNumeric)).toContain('tabular-nums');
});
