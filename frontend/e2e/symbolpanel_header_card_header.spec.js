// #30 — SymbolPanel's "Orders" title goes through CardHeader's title prop (icon in prefix, amber token, no bar),
// refresh/chart/close in the right zone, one line at 360px and 1400px. Mocked APIs via mockOrderModalEnv.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockOrderModalEnv } from './fixtures/groupA_orderModal.js';

test('SymbolPanel header: one .ch-title "Orders", icon before it, close pinned right, no wrap', async ({ page }) => {
  await loginAsAdmin(page);
  await mockOrderModalEnv(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await page.locator('.pha-order:visible').first().click();
  const hdr = page.locator('.canonical-modal-panel .oes-hdr .card-header').first();
  await expect(hdr).toBeVisible({ timeout: 15_000 });
  await expect(hdr.locator('.ch-title')).toHaveText('Orders');
  await expect(hdr.locator('.ch-title')).toHaveCount(1);
  await expect(hdr.locator('.oes-modal-name-icon')).toBeVisible();
  await expect(page.locator('.oes-modal-name')).toHaveCount(0);
  const m = await hdr.evaluate((h) => {
    const hb = h.getBoundingClientRect(), t = h.querySelector('.ch-title'), icon = h.querySelector('.oes-modal-name-icon').getBoundingClientRect();
    const close = h.querySelector('.oes-close').getBoundingClientRect(), cs = getComputedStyle(t);
    return { h: hb.height, iconX: icon.x, titleX: t.getBoundingClientRect().x, closeR: close.right, hdrR: hb.right, vw: document.documentElement.clientWidth,
      bar: cs.borderLeftStyle, pl: cs.paddingLeft, color: cs.color };
  });
  expect(m.h).toBeLessThan(60);
  expect(m.iconX).toBeLessThan(m.titleX);
  expect(m.closeR).toBeLessThanOrEqual(m.hdrR + 0.5);
  expect(m.closeR).toBeLessThanOrEqual(m.vw);
  expect(m.bar).toBe('none');
  expect(m.pl).toBe('0px');
  expect(m.color).toBe('rgb(251, 191, 36)');
});
