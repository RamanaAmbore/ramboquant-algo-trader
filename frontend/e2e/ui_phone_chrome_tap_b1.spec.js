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
    expect(after.h).toBeGreaterThanOrEqual(44);
    expect(after.w).toBeGreaterThanOrEqual(box.width);
    expect(after.pos).toBe('relative');
  } else {
    expect(after.content).toBe('none');
  }
});

test('touch hit areas never steal taps from a neighbouring icon button (dense card-control rows)', async ({ page, isMobile }) => {
  await openPulse(page);
  await expect(page.locator('.algo-icon-btn').first()).toBeVisible({ timeout: 20_000 });
  const res = await page.evaluate(() => {
    const btns = [...document.querySelectorAll('.algo-icon-btn')].filter((b) => { const r = b.getBoundingClientRect(); return r.width > 0 && r.top > 12 && r.bottom < innerHeight - 1 && r.right < innerWidth - 1; });
    const out = { pairs: 0, bad: [], above: [] };
    const owner = (x, y) => document.elementFromPoint(x, y);
    for (const b of btns) {
      const r = b.getBoundingClientRect();
      const cx = r.left + r.width / 2;
      // (b) ~10px above the visible box (inside the 44px zone) still resolves to this button
      const top = owner(cx, r.top - 8);
      // an ancestor with overflow != visible (card-header scroll strip) legitimately clips the pseudo-element
      let clipped = false;
      for (let a = b.parentElement; a && a !== document.body; a = a.parentElement) {
        const cs = getComputedStyle(a);
        if (cs.overflowY !== 'visible' || cs.overflowX !== 'visible') {
          if (r.top - 8 < a.getBoundingClientRect().top) { clipped = true; break; }
        }
      }
      if (!clipped && r.top - 8 > 0 && top && !(top === b || b.contains(top))) {
        // only a failure when nothing interactive sits there (header chrome can legitimately own that point)
        // fixed/sticky page chrome (the NavStrip, navbar) legitimately owns points above a header button
        let chrome = false;
        for (let a = top; a; a = a.parentElement) { const p = getComputedStyle(a).position; if (p === 'fixed' || p === 'sticky') { chrome = true; break; } }
        if (!chrome && !top.closest('button, a, input, select, [role="button"]')) out.above.push(b.getAttribute('aria-label') || b.className);
      }
      // (a) 1px inside every edge resolves to this button, never to a neighbour's expanded zone
      for (const [x, y] of [[r.left + 1, r.top + r.height / 2], [r.right - 1, r.top + r.height / 2], [cx, r.top + 1], [cx, r.bottom - 1]]) {
        const hit = owner(x, y);
        if (!(hit === b || b.contains(hit))) out.bad.push({ btn: b.getAttribute('aria-label') || b.className, hit: hit && (hit.getAttribute('aria-label') || hit.className) });
      }
      out.pairs += 1;
    }
    return out;
  });
  expect(res.pairs).toBeGreaterThan(0);
  // desktop (fine pointer) has no pseudo-element at all, so the geometry is trivially untouched there
  expect(isMobile || res.bad.length === 0).toBe(true);
  expect(res.bad, JSON.stringify(res.bad)).toEqual([]);
  if (isMobile) expect(res.above, JSON.stringify(res.above)).toEqual([]);
});
