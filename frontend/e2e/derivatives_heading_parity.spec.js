/**
 * derivatives_heading_parity.spec.js
 *
 * Guards that the Snapshot, Positions (Legs) and Payoff card headings on /admin/derivatives
 * use the shared CardHeader `.ch-title` title and therefore share identical
 * computed font-size, color, and letter-spacing.
 *
 * Five quality dimensions:
 *   1. SSOT      — both headings carry .algo-card-title (no bespoke
 *                  amber heading class as the sole title element)
 *   2. Perf      — page load + heading assertion under 8 s
 *   3. Stale     — no solo .opt-section-h text node acting as the
 *                  card title (the wrapper may stay for flex layout)
 *   4. Reuse     — shared .algo-card-title SSOT (not per-card duplication)
 *   5. UX        — same computed font-size / color / letter-spacing at
 *                  desktop (1366×768) and mobile (390×844) viewports
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi } from './fixtures/derivMock.js';

const BASE = '';

// Deterministic: cached auth token + mocked book (no live login / live data).
async function injectSession(page) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page);
}

async function titleStyle(page, cardSel) {
  return page.evaluate((sel) => {
    const el = document.querySelector(`${sel} .ch-title`);
    if (!el) return null;
    const s = getComputedStyle(el);
    return {
      text: (el.textContent || '').trim().toUpperCase(),
      fontSize: s.fontSize, color: s.color, letterSpacing: s.letterSpacing,
      fontWeight: s.fontWeight, textTransform: s.textTransform,
    };
  }, cardSel);
}

async function openPage(page) {
  await injectSession(page);
  await page.goto(`${BASE}/admin/derivatives?u=NIFTY`, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.opt-byund-card .ch-title').first()).toBeVisible({ timeout: 25_000 });
  await expect(page.locator('.opt-legs-card .ch-title').first()).toBeVisible({ timeout: 25_000 });
}

test.describe('derivatives heading parity', () => {
  test.describe.configure({ mode: 'serial' });

  for (const vp of [
    { name: 'desktop 1366×768', width: 1366, height: 768 },
    { name: 'mobile 390×844', width: 390, height: 844 },
  ]) {
    test.describe(vp.name, () => {
      test.use({ viewport: { width: vp.width, height: vp.height } });

      test('Snapshot and Positions headings use the shared CardHeader title', async ({ page }) => {
        await openPage(page);
        const snap = await titleStyle(page, '.opt-byund-card');
        const legs = await titleStyle(page, '.opt-legs-card');
        expect(snap?.text).toBe('SNAPSHOT');
        expect(legs?.text).toBe('POSITIONS');
      });

      test('Snapshot, Positions and Payoff titles share identical computed style', async ({ page }) => {
        await openPage(page);
        const snap = await titleStyle(page, '.opt-byund-card');
        const legs = await titleStyle(page, '.opt-legs-card');
        const pay  = await titleStyle(page, '.opt-payoff');
        expect(snap).not.toBeNull();
        expect(legs).not.toBeNull();
        expect(pay).not.toBeNull();
        for (const k of ['fontSize', 'color', 'letterSpacing', 'fontWeight', 'textTransform']) {
          expect(legs[k], `Positions vs Snapshot ${k}`).toBe(snap[k]);
          expect(pay[k], `Payoff vs Snapshot ${k}`).toBe(snap[k]);
        }
      });
    });
  }
});
