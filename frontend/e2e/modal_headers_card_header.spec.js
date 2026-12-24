// #30 — modal title bars are the shared CardHeader `modal` variant: one .ch-title left, the close button
// right, no CardControls, one line at 360px and 1400px. Mocked APIs (every /api call answered with {}).
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { loginAsAdmin } from './fixtures/auth.js';

async function toPulse(page) {
  await loginAsAdmin(page);
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.route('**/api/watchlist/', (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify([{ id: 1, name: 'Default', is_default: true, items: [] }]) }));
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.mp-bucket-wrap').first()).toBeVisible({ timeout: 30_000 });
}

async function assertModalHeader(page, panel, titleText, closeSel) {
  const hdr = panel.locator('.card-header.canonical-modal-header').first();
  await expect(hdr).toBeVisible();
  await expect(hdr.locator('.ch-title')).toHaveText(titleText);
  await expect(hdr.locator('.ch-title')).toHaveCount(1);
  await expect(hdr.locator('.ch-sep')).toHaveCount(0);
  // CardControls (search / download / fullscreen / refresh) are suppressed in the modal variant.
  await expect(hdr.locator('.card-controls, [aria-label*="Filter" i], [title="Expand to fullscreen"]')).toHaveCount(0);
  const close = hdr.locator(closeSel);
  await expect(close).toBeVisible();
  const m = await hdr.evaluate((h, sel) => {
    const hb = h.getBoundingClientRect();
    const cb = h.querySelector(sel).getBoundingClientRect();
    const t = h.querySelector('.ch-title');
    return { hdrH: hb.height, hdrRight: hb.right, closeRight: cb.right, closeLeft: cb.left, titleLeft: t.getBoundingClientRect().left,
      vw: document.documentElement.clientWidth, font: getComputedStyle(t).fontWeight, tt: getComputedStyle(t).textTransform };
  }, closeSel);
  expect(m.hdrH).toBeLessThan(60);                 // one line, never wrapped
  expect(m.closeRight).toBeLessThanOrEqual(m.vw);  // inside the viewport
  expect(m.closeRight).toBeLessThanOrEqual(m.hdrRight + 0.5);
  expect(m.closeLeft).toBeGreaterThan(m.titleLeft);
  expect(m.font).toBe('800');
  expect(m.tt).toBe('uppercase');
}

test.describe('modal headers use the shared CardHeader modal variant (#30)', () => {
  test('Add to Pulse modal: title via CardHeader, close pinned right', async ({ page }) => {
    await toPulse(page);
    await page.locator('button[aria-label="Add to watchlist"], button.mp-add-btn').first().click();
    const modal = page.locator('[role="dialog"]').filter({ has: page.locator('.search-modal') }).first();
    await expect(modal).toBeVisible({ timeout: 5000 });
    await assertModalHeader(page, modal, 'Manage watchlists', '.search-close');
    await modal.locator('.search-close').click();
    await expect(modal).not.toBeVisible();
  });

  test('Chart modal: icon + title via CardHeader, refresh + close pinned right', async ({ page }) => {
    await toPulse(page);
    const btn = page.locator('button.pha-chart');
    await expect(btn).toBeVisible({ timeout: 10_000 });
    await btn.click();
    const modal = page.locator('.cm-modal');
    await expect(modal).toBeVisible({ timeout: 10_000 });
    await assertModalHeader(page, modal, 'Charts', '.cm-close');
    await expect(modal.locator('.card-header .cm-title-icon')).toHaveCount(1);
    await expect(modal.locator('.card-header .cm-refresh-btn')).toBeVisible();
    await modal.locator('.cm-close').click();
    await expect(modal).not.toBeVisible();
  });

  test('every converted modal passes its title through CardHeader modal (no hand-rolled header class left)', () => {
    const files = ['AddToPulseModal', 'PulseOptionPickerModal', 'BrokerHealthBadge', 'NavCardBreakdown', 'PositionStrip', 'ChartModal']
      .map((n) => `../src/lib/${n}.svelte`);
    files.push('../src/routes/(algo)/automation/+page.svelte');
    for (const f of files) {
      const src = readFileSync(new URL(f, import.meta.url), 'utf8');
      expect(src, f).toMatch(/<CardHeader modal /);
      expect(src, f).not.toMatch(/class="[^"]*canonical-modal-header/);
    }
  });
});
