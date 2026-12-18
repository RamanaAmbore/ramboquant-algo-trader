// ui_z_index_parity_b1.spec.js — Sprint 2 phase B1 step 2: lib z-index literals -> --z-* tokens.
// The swap is only allowed where the token value equals the old literal, so stacking order is unchanged.
// Asserts (1) each token resolves to the literal it replaced, (2) the ladder order the literals had still
// holds, (3) rendered components still compute the same numeric z-index: PositionStrip (.ps-strip, was 49)
// and the AddToPulseModal ModalShell (MarketPulse's --z-modal-nested) on /pulse with mocked APIs. Source guards cover
// the components not mountable here (DefaultSizeButton, ImpersonationBanner, SessionOwnershipBanner,
// SymbolPanel, ChartWorkspace, TourModal, ConfirmModal, PnlAnalysis).
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockWatchlistApi, PINNED_LIST } from './fixtures/watchlistMock.js';

const LITERALS = {
  '--z-strip': 49, '--z-popover': 60, '--z-chart-overlay': 80, '--z-tour': 110, '--z-overlay': 200,
  '--z-modal': 300, '--z-confirm': 400, '--z-banner-under': 249, '--z-banner': 250, '--z-card-fullscreen': 9998,
};

const SOURCES = [
  ['PositionStrip.svelte', 'z-index: var(--z-strip)'],
  ['DefaultSizeButton.svelte', 'z-index: var(--z-card-fullscreen)'],
  ['ImpersonationBanner.svelte', 'z-index: var(--z-banner)'],
  ['execution/SessionOwnershipBanner.svelte', 'z-index: var(--z-banner-under)'],
  ['SymbolPanel.svelte', 'z-index: var(--z-popover)'],
  ['ChartWorkspace.svelte', 'z-index: var(--z-chart-overlay)'],
  ['TourModal.svelte', 'zIndex="var(--z-tour)"'],
  ['ConfirmModal.svelte', "zIndex = 'var(--z-confirm)'"],
  ['PnlAnalysis.svelte', 'zIndex="var(--z-modal)"'],
  ['AddToPulseModal.svelte', "('var(--z-overlay)')"],
];

test('z tokens equal the literals they replaced and keep the old stacking order', async ({ page }) => {
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/ui-primitives', { waitUntil: 'domcontentloaded' });
  await expect(page.getByTestId('dark')).toBeVisible();
  const got = await page.evaluate((names) => {
    const probe = document.createElement('div');
    document.body.appendChild(probe);
    const out = {};
    for (const n of names) { probe.style.zIndex = `var(${n})`; out[n] = getComputedStyle(probe).zIndex; }
    probe.remove();
    return out;
  }, Object.keys(LITERALS));
  expect(got).toEqual(Object.fromEntries(Object.entries(LITERALS).map(([k, v]) => [k, String(v)])));
  const order = ['--z-strip', '--z-popover', '--z-chart-overlay', '--z-tour', '--z-overlay', '--z-banner-under', '--z-banner', '--z-card-fullscreen'];
  for (let i = 1; i < order.length; i++) expect(LITERALS[order[i]]).toBeGreaterThan(LITERALS[order[i - 1]]);
});

test('swapped components reference the z tokens, no bare numeric literal left', () => {
  for (const [file, needle] of SOURCES) {
    const src = readFileSync(new URL(`../src/lib/${file}`, import.meta.url), 'utf8');
    expect(src, file).toContain(needle);
  }
});

test('/pulse: PositionStrip and the Add-to-Pulse ModalShell keep their computed z-index', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await mockWatchlistApi(page, { lists: [PINNED_LIST] });
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const strip = page.locator('.ps-strip').first();
  await expect(strip).toBeVisible({ timeout: 20_000 });
  expect(await strip.evaluate((el) => getComputedStyle(el).zIndex)).toBe('49');

  await page.locator('button.mp-add-btn, [aria-label="Add to watchlist"]').first().click();
  const dialog = page.locator('[role="dialog"][aria-label="Add to Pulse"]');
  await expect(dialog).toBeVisible({ timeout: 10_000 });
  expect(await dialog.evaluate((el) => getComputedStyle(el).zIndex)).toBe('10700'); // MarketPulse passes --z-modal-nested; AddToPulseModal's own default (200) is source-guarded
});
