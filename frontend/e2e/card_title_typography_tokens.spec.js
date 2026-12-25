// #30 group C — card titles render with the shared title tokens (mono family, --fs-sm, 700, uppercase via CSS)
// and the dashboard Agent activity title is plain-cased text uppercased by CSS (no literal uppercase string).
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

test('dashboard Agent activity title uses the shared title typography', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  const t = page.locator('section.dash-agent .ch-title').first();
  await expect(t).toBeVisible({ timeout: 20_000 });
  expect((await t.textContent()).trim()).toBe('Agent activity');
  const got = await t.evaluate((el) => {
    const cs = getComputedStyle(el), b = getComputedStyle(document.body);
    return { ff: cs.fontFamily, fs: cs.fontSize, fw: cs.fontWeight, tt: cs.textTransform,
      tokFf: b.getPropertyValue('--font-numeric').trim(), tokFs: b.getPropertyValue('--fs-sm').trim() };
  });
  expect(got.tt).toBe('uppercase');
  expect(got.fw).toBe('700');
  expect(got.ff).toContain('monospace');
  const rem = await page.evaluate(() => parseFloat(getComputedStyle(document.documentElement).fontSize));
  expect(parseFloat(got.fs)).toBeCloseTo(parseFloat(got.tokFs) * rem, 1);
});
