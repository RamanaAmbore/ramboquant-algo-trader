// ui_icon_adoption_b1.spec.js — Sprint 2 phase B1 step 4 (inline SVG -> shared icons).
// Inline copies that were pixel-identical to icons/{Trend,Expand,Close}Icon now use them:
// FullscreenButton (ExpandIcon 13), PageHeaderActions + SymbolPanel chart button (TrendIcon 13),
// OrderTimelineDrawer close (CloseIcon sm 14, stroke 1.8). Asserts the rendered svg geometry and
// stroke on /pulse (mocked APIs) is what the inline markup produced, desktop + mobile-portrait.
// Left inline on purpose: LogPanel expand (no stroke-linejoin round -> different corners),
// ChartModal title glyph (parent-scoped .cm-title-icon class), Toast (string-built {@html}).
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockWatchlistApi, PINNED_LIST } from './fixtures/watchlistMock.js';

const src = (f) => readFileSync(new URL(`../src/lib/${f}`, import.meta.url), 'utf8');

test('adopters import the shared icon and carry no inline copy of its path', () => {
  const cases = [
    ['FullscreenButton.svelte', 'ExpandIcon', 'M2 6V2h4M14 6V2h-4M2 10v4h4M14 10v4h-4'],
    ['PageHeaderActions.svelte', 'TrendIcon', 'M2 13h12M3 11l3-4 3 2 4-6'],
    ['SymbolPanel.svelte', 'TrendIcon', 'M2 13h12M3 11l3-4 3 2 4-6'],
    ['order/OrderTimelineDrawer.svelte', 'CloseIcon', 'M2 2l10 10M12 2L2 12'],
  ];
  for (const [file, icon, path] of cases) {
    const s = src(file);
    expect(s, file).toContain(`import ${icon} from '$lib/icons/${icon}.svelte'`);
    expect(s, file).not.toContain(path);
  }
});

test('/pulse: fullscreen button renders the 13px expand glyph with the original stroke', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await mockWatchlistApi(page, { lists: [PINNED_LIST] });
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const svg = page.locator('button[aria-label^="Expand"] svg').first();
  await expect(svg).toBeVisible({ timeout: 20_000 });
  const geo = await svg.evaluate((el) => {
    const p = el.querySelector('path');
    const cs = getComputedStyle(p);
    return {
      w: el.getAttribute('width'), h: el.getAttribute('height'), vb: el.getAttribute('viewBox'),
      d: p.getAttribute('d'), sw: cs.strokeWidth, cap: cs.strokeLinecap, join: cs.strokeLinejoin, fill: cs.fill,
      hidden: el.getAttribute('aria-hidden'),
    };
  });
  expect(geo).toMatchObject({
    w: '13', h: '13', vb: '0 0 16 16', d: 'M2 6V2h4M14 6V2h-4M2 10v4h4M14 10v4h-4',
    sw: '1.5px', cap: 'round', join: 'round', fill: 'none', hidden: 'true',
  });
});
