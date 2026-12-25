// #30 — AgentFireModal title bar is the shared CardHeader modal variant: fire name as the title, tier/sim/branch/topic
// chips left, close right, one line; the "when" text sits under the bar. Mount: /ui-primitives (mocked /api).
import { test, expect } from '@playwright/test';

test('AgentFireModal header: one title, chips left, close right, no wrap', async ({ page }) => {
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/ui-primitives', { waitUntil: 'domcontentloaded' });
  await page.getByTestId('dark').getByTestId('open-agentfire').click();
  const modal = page.locator('.afm-modal');
  await expect(modal).toBeVisible();
  const hdr = modal.locator('.card-header.canonical-modal-header');
  await expect(hdr.locator('.ch-title')).toHaveText('Demo agent fired');
  await expect(hdr.locator('.afm-tier')).toHaveText('HIGH');
  await expect(hdr.locator('.afm-sim')).toHaveText('SIMULATOR');
  await expect(hdr.locator('.afm-branch')).toHaveText('[dev]');
  await expect(hdr.locator('.afm-topic')).toHaveText('risk');
  await expect(hdr.locator('.ch-sep')).toHaveCount(0);
  await expect(modal.locator('.afm-header, .afm-name, .afm-tier-row')).toHaveCount(0);
  await expect(modal.locator('.afm-when')).toHaveText('LTP above 100');
  const m = await hdr.evaluate((h) => {
    const hb = h.getBoundingClientRect(), cb = h.querySelector('.afm-close').getBoundingClientRect();
    return { h: hb.height, closeRight: cb.right, hdrRight: hb.right, vw: document.documentElement.clientWidth };
  });
  expect(m.h).toBeLessThan(60);
  expect(m.closeRight).toBeLessThanOrEqual(m.hdrRight + 0.5);
  expect(m.closeRight).toBeLessThanOrEqual(m.vw);
  await hdr.locator('.afm-close').click();
  await expect(modal).toHaveCount(0);
});
