// ui_phone_chrome_tap_b1.spec.js — Sprint 2 phase B1 step 6.
// (a) Lib page-chrome phone breakpoint converged on 640px (ToastContainer, AccountMultiSelect,
//     ImpersonationBanner were 600px): at exactly 640px the phone rule applies, at 641px it does not.
// (b) .algo-icon-btn / canonical-modal-header buttons get a >= 44x44 touch hit area via a transparent
//     ::after under (hover: none) and (pointer: coarse) only; the visible button box is unchanged and
//     desktop (fine pointer) gets no pseudo-element.
// Mounted on /pulse with mocked APIs (fixtures), desktop + mobile-portrait projects.
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockWatchlistApi, PINNED_LIST } from './fixtures/watchlistMock.js';

const src = (f) => readFileSync(new URL(`../src/lib/${f}`, import.meta.url), 'utf8');

async function openPulse(page) {
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await mockWatchlistApi(page, { lists: [PINNED_LIST] });
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
}

test('page-chrome components use the single 640px phone cut', () => {
  for (const f of ['ToastContainer.svelte', 'AccountMultiSelect.svelte', 'ImpersonationBanner.svelte']) {
    const s = src(f);
    expect(s, f).toContain('@media (max-width: 640px)');
    expect(s, f).not.toContain('@media (max-width: 600px)');
  }
});

test('AccountMultiSelect phone rule flips at 640px, not 600px', async ({ page }) => {
  await openPulse(page);
  const ams = page.locator('.ams').first();
  await page.setViewportSize({ width: 640, height: 800 });
  await expect(ams).toBeAttached({ timeout: 20_000 });
  await expect.poll(() => ams.evaluate((el) => getComputedStyle(el).maxWidth)).toBe('102.4px');
  await page.setViewportSize({ width: 641, height: 800 });
  await expect.poll(() => ams.evaluate((el) => getComputedStyle(el).maxWidth)).not.toBe('102.4px');
});

test('icon buttons: >=44px touch hit area on coarse pointers, visible box unchanged', async ({ page, isMobile }) => {
  await openPulse(page);
  const btn = page.locator('.algo-icon-btn').first();
  await expect(btn).toBeVisible({ timeout: 20_000 });
  const box = await btn.boundingBox();
  expect(box.width).toBeLessThan(30);
  expect(box.height).toBeLessThan(30);
  const after = await btn.evaluate((el) => {
    const cs = getComputedStyle(el, '::after');
    return { content: cs.content, w: parseFloat(cs.width), h: parseFloat(cs.height), pos: getComputedStyle(el).position };
  });
  if (isMobile) {
    expect(after.content).not.toBe('none');
    expect(after.w).toBeGreaterThanOrEqual(44);
    expect(after.h).toBeGreaterThanOrEqual(44);
    expect(after.pos).toBe('relative');
  } else {
    expect(after.content).toBe('none');
  }
});
