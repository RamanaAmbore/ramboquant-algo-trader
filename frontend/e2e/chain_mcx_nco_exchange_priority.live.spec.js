/**
 * chain_mcx_nco_exchange_priority.spec.js
 *
 * Regression guard: the per-underlying instrument indexes must keep one
 * exchange (MCX over NCO) so the GOLD/GOLDM Chain defaults to an MCX expiry
 * (NCO-only expiries have no chain data → every bid/ask "—") and findOption
 * never resolves to an NCO contract. Live check — targets a real instruments
 * feed, so run with PLAYWRIGHT_BASE_URL=https://dev.ramboq.com after deploy.
 * Offline coverage: __tests__/data/instrumentsExchangePriority.test.js.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

for (const sym of ['GOLD', 'GOLDM']) {
  test(`${sym} chain defaults to an MCX expiry with real quotes`, async ({ page }) => {
    await mockMarketStatus(page);   // quotes render as bid/ask only while open (#24)
    await loginAsAdmin(page);
    const chainReqs = [];
    page.on('response', async (r) => {
      if (r.url().includes('chain-quotes')) {
        try { chainReqs.push((await r.json()).rows?.length || 0); } catch { /* ignore */ }
      }
    });
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
    await page.locator('button.pha-order').first().click({ timeout: 30000 });
    await page.locator('.oes-modal').first().waitFor({ timeout: 15000 });
    const inp = page.locator('.oes-modal input').first();
    await inp.fill(sym);
    await page.waitForTimeout(2500);
    const rows = page.locator('.ssi-drop .ssi-row');
    const texts = await rows.allInnerTexts();
    const idx = Math.max(0, texts.findIndex((t) => t.split(/\s+/)[0].trim().toUpperCase() === sym));
    await rows.nth(idx).click();
    const ctab = page.locator('.oes-modal button').filter({ hasText: /chain/i }).first();
    await expect(ctab).toBeEnabled({ timeout: 15000 });
    await ctab.click();
    await page.waitForTimeout(8000);
    const r = await page.evaluate(() => {
      const ph = (s) => !s || s === '—' || s === '-';
      const bids = [...document.querySelectorAll('.chain-cell-bid')].map((e) => e.textContent.trim());
      return { bids: bids.length, real: bids.filter((s) => !ph(s)).length };
    });
    expect(r.bids).toBeGreaterThan(0);
    expect(r.real).toBeGreaterThan(0);
    expect(chainReqs.some((n) => n > 0)).toBe(true);
  });
}
