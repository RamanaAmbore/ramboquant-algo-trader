/**
 * chain_tab_api_driven.spec.js
 *
 * OptionChainTab data-flow contract (updated 2026-12-15 — the original
 * "Option B" premise, expiry list fetched from /api/options/chain-quotes,
 * is gone: expiries and the strike grid now come INSTANTLY from the local
 * instruments cache; /api/options/chain-quotes?...&prices=1 is only the
 * bid/ask overlay on top of that grid).
 *
 * Deterministic: the chain-quotes endpoint is mocked with page.route (a wide
 * synthetic strike ladder, so whichever real NIFTY strikes the instruments
 * cache renders get prices). The chain is opened through the real /orders
 * symbol picker -> Chain tab, same path as chain_symbol_expiry_merge.spec.js.
 *
 * Contract guarded:
 *   - expiry dropdown + strike rows render without ANY expiry-list API call
 *   - the only chain-quotes traffic is `underlying&expiry&prices=1` (GET)
 *   - bid/ask cells show '—' until prices arrive, then real values, with the
 *     grid never remounting (two-phase)
 *   - one prices request in flight per tab; poll cadence >= 10 s
 *   - Buy buttons are enabled once the grid renders
 *   - mobile rows get more vertical room than desktop (same font size)
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockChainInstruments, fixtureOption } from './fixtures/chainInstruments.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const STRIKES = Array.from({ length: 161 }, (_, i) => 20000 + i * 50); // 20000..28000 = the fixture's NIFTY ladder

function ladder() {
  return STRIKES.map((k) => ({
    k: String(k),
    ce_sym: `NIFTY-MOCK${k}CE`, ce_ls: 75, ce_bid: 120.5, ce_ask: 121.0, ce_depth_available: true,
    pe_sym: `NIFTY-MOCK${k}PE`, pe_ls: 75, pe_bid: 85.0, pe_ask: 85.5, pe_depth_available: true,
  }));
}

/**
 * Install the chain-quotes mock and record every request.
 * @param {import('@playwright/test').Page} page
 * @param {{ pricesDelayMs?: number }} [opts]
 */
async function mockChainQuotes(page, opts = {}) {
  /** @type {{url: string, method: string, t: number}[]} */
  const calls = [];
  await page.route('**/api/options/chain-quotes**', async (route) => {
    const req = route.request();
    calls.push({ url: req.url(), method: req.method(), t: Date.now() });
    if (opts.pricesDelayMs) await new Promise((r) => setTimeout(r, opts.pricesDelayMs));
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ underlying: 'NIFTY', expiry: '', exchange: 'NFO', rows: ladder() }),
    });
  });
  return calls;
}

/** Open a root's Chain tab (NIFTY by default) through the real order-entry shell. */
async function openNiftyChain(page, root = 'NIFTY') {
  await mockChainInstruments(page);
  await page.goto('/orders', { waitUntil: 'domcontentloaded', timeout: 30000 });
  const symInput = page.locator('.ssi-input').first();
  await expect(symInput).toBeVisible({ timeout: 15_000 });
  await symInput.fill(root);
  const sugg = page.locator('.ssi-drop .ssi-row').first();
  await expect(sugg).toBeVisible({ timeout: 10_000 });
  await sugg.click({ force: true });
  const chainTab = page.getByRole('tab', { name: /Chain/i }).first();
  await expect(chainTab).toBeEnabled({ timeout: 15_000 });
  await chainTab.click();
  await expect(page.locator('.oct-root').first()).toBeVisible({ timeout: 15_000 });
}

const isPrices = (u) => u.includes('prices=1');

test.describe('OptionChainTab — instruments-driven grid + prices overlay', () => {
  test.beforeEach(async ({ page }) => {
    // Bid/ask cells render only while the chain's exchange is open (issue #24):
    // pin the server status so the spec does not depend on the wall clock.
    await mockMarketStatus(page);
    await loginAsAdmin(page);
  });

  test('1: expiry dropdown populates from the instruments cache — no expiry-list API call', async ({ page }) => {
    const calls = await mockChainQuotes(page);
    await openNiftyChain(page);
    const trigger = page.locator('.oct-expiry-pick .rbq-select-trigger').first();
    await expect(trigger).toBeVisible({ timeout: 10_000 });
    await expect(trigger).not.toHaveText(/^\s*$/);
    await trigger.click();
    const options = page.locator('.oct-expiry-pick .rbq-select-panel .rbq-select-option');
    expect(await options.count()).toBeGreaterThanOrEqual(1);
    await page.keyboard.press('Escape');
    const expiryListCalls = calls.filter((c) => !/expiry=[^&]+/.test(c.url));
    expect(expiryListCalls, 'no chain-quotes call without an expiry').toHaveLength(0);
  });

  test('2: strike rows render and bid/ask overlay arrives from chain-quotes?prices=1', async ({ page }) => {
    const calls = await mockChainQuotes(page);
    await openNiftyChain(page);
    await expect(page.locator('.chain-row').first()).toBeVisible({ timeout: 10_000 });
    expect(await page.locator('.chain-row').count()).toBeGreaterThanOrEqual(1);
    await expect.poll(async () => {
      const t = await page.locator('.chain-cell-bid').allInnerTexts();
      return t.filter((s) => s.trim() && s.trim() !== '—').length;
    }, { timeout: 10_000 }).toBeGreaterThan(0);
    expect(calls.some((c) => isPrices(c.url))).toBe(true);
  });

  test('3: CE Buy button is enabled once the grid renders', async ({ page }) => {
    await mockChainQuotes(page);
    await openNiftyChain(page);
    const ceBuy = page.locator('.chain-td-ce .chain-btn-buy').first();
    await expect(ceBuy).toBeVisible({ timeout: 10_000 });
    await expect(ceBuy).toBeEnabled();
  });

  test('4: chain-quotes is called GET with underlying + expiry + prices=1', async ({ page }) => {
    const calls = await mockChainQuotes(page);
    await openNiftyChain(page);
    await expect.poll(() => calls.filter((c) => isPrices(c.url)).length, { timeout: 10_000 }).toBeGreaterThan(0);
    const c = calls.find((x) => isPrices(x.url));
    expect(c.method).toBe('GET');
    expect(c.url).toMatch(/underlying=NIFTY/i);
    expect(c.url).toMatch(/expiry=\d{4}-\d{2}-\d{2}/);
  });

  test('5: changing the expiry fires a fresh prices request for the new expiry', async ({ page }) => {
    const calls = await mockChainQuotes(page);
    await openNiftyChain(page);
    await expect.poll(() => calls.filter((c) => isPrices(c.url)).length, { timeout: 10_000 }).toBeGreaterThan(0);
    const firstExpiry = calls.find((c) => isPrices(c.url)).url.match(/expiry=([^&]+)/)[1];
    const trigger = page.locator('.oct-expiry-pick .rbq-select-trigger').first();
    await trigger.click();
    const options = page.locator('.oct-expiry-pick .rbq-select-panel .rbq-select-option');
    expect(await options.count(), 'NIFTY lists more than one expiry').toBeGreaterThan(1);
    await options.nth(1).click();
    await expect.poll(
      () => calls.filter((c) => isPrices(c.url) && !c.url.includes(`expiry=${firstExpiry}`)).length,
      { timeout: 10_000 },
    ).toBeGreaterThan(0);
  });

  test('5b: MCX expiry whose underlying future is not the front month still shows its prices (#54)', async ({ page }) => {
    // The header chip is deliberately blank for such an expiry; that null symbol
    // used to crash the panel and freeze it on "Fetching live prices…".
    /** @type {string[]} */
    const pageErrors = [];
    page.on('pageerror', (e) => pageErrors.push(e.message));
    await page.route('**/api/options/chain-quotes**', (route) => {
      const second = !route.request().url().includes(`expiry=${fixtureOption('GOLD', 0, 125000, 'CE').x}`);
      const rows = Array.from({ length: 31 }, (_, i) => ({
        k: String(120000 + i * 500),
        ce_bid: second ? 777 : 111, ce_ask: second ? 778 : 112, ce_depth_available: true,
        pe_bid: second ? 777 : 111, pe_ask: second ? 778 : 112, pe_depth_available: true,
      }));
      return route.fulfill({ json: { underlying: 'GOLD', expiry: '', exchange: 'MCX', rows } });
    });
    await openNiftyChain(page, 'GOLD');
    const firstBid = page.locator('.chain-cell-bid').first();
    await expect(firstBid).toContainText('111', { timeout: 10_000 });
    await page.locator('.oct-expiry-pick .rbq-select-trigger').first().click();
    await page.locator('.oct-expiry-pick .rbq-select-panel .rbq-select-option').nth(1).click();
    await expect(firstBid).toContainText('777', { timeout: 10_000 });
    await expect(page.locator('.chain-fetching-overlay')).toHaveCount(0);
    expect(pageErrors.filter((m) => /toUpperCase/.test(m))).toEqual([]);
  });

  test('6: chain grid appears quickly — no instruments download wait', async ({ page }) => {
    await mockChainQuotes(page);
    await openNiftyChain(page);
    const t0 = Date.now();
    await expect(page.locator('.chain-row').first()).toBeVisible({ timeout: 5_000 });
    expect(Date.now() - t0).toBeLessThan(5_000);
  });

  test('7: PE Buy button is enabled once the grid renders', async ({ page }) => {
    await mockChainQuotes(page);
    await openNiftyChain(page);
    const peBuy = page.locator('.chain-td-pe .chain-btn-buy').first();
    await expect(peBuy).toBeVisible({ timeout: 10_000 });
    await expect(peBuy).toBeEnabled();
  });

  test('8: OptionChainTab mounts (oct-root + chain markup present)', async ({ page }) => {
    await mockChainQuotes(page);
    await openNiftyChain(page);
    const has = await page.evaluate(() => {
      const h = document.documentElement.outerHTML;
      return h.includes('oct-') && h.includes('chain-');
    });
    expect(has).toBe(true);
  });

  test('9: two-phase — grid visible with — before prices arrive, prices overlay without remount', async ({ page }) => {
    const calls = await mockChainQuotes(page, { pricesDelayMs: 2500 });
    await openNiftyChain(page);
    const firstRow = page.locator('.chain-row').first();
    await expect(firstRow).toBeVisible({ timeout: 10_000 });
    // Phase 1: bid cells are placeholders while the (delayed) prices call is pending.
    const early = (await page.locator('.chain-cell-bid').allInnerTexts()).map((s) => s.trim());
    expect(early.length).toBeGreaterThan(0);
    expect(early.every((s) => s === '' || s === '—')).toBe(true);
    // Tag the row element — a remount would drop the tag.
    await firstRow.evaluate((el) => { el.setAttribute('data-mount-probe', '1'); });
    // Phase 2: real values overlay.
    await expect.poll(async () => {
      const t = await page.locator('.chain-cell-bid').allInnerTexts();
      return t.filter((s) => s.trim() && s.trim() !== '—').length;
    }, { timeout: 15_000 }).toBeGreaterThan(0);
    await expect(page.locator('.chain-row[data-mount-probe="1"]').first()).toBeVisible();
    expect(calls.some((c) => isPrices(c.url))).toBe(true);
  });

  test('10: only one prices request is in flight at a time', async ({ page }) => {
    const calls = await mockChainQuotes(page, { pricesDelayMs: 2000 });
    await openNiftyChain(page);
    await expect.poll(() => calls.filter((c) => isPrices(c.url)).length, { timeout: 10_000 }).toBeGreaterThan(0);
    const atStart = calls.filter((c) => isPrices(c.url)).length;
    await page.waitForTimeout(800); // still inside the 2 s hold
    expect(calls.filter((c) => isPrices(c.url)).length).toBe(atStart);
  });

  test('11: prices poll cadence is >= 10 s — no second prices call within 5 s of the first', async ({ page }) => {
    const calls = await mockChainQuotes(page);
    await openNiftyChain(page);
    await expect.poll(() => calls.filter((c) => isPrices(c.url)).length, { timeout: 10_000 }).toBeGreaterThan(0);
    const first = calls.filter((c) => isPrices(c.url))[0].t;
    await page.waitForTimeout(5000);
    const early = calls.filter((c, i) => isPrices(c.url) && c.t !== first && c.t - first < 5000);
    expect(early.length).toBe(0);
  });

  test('Fix #8: instruments error banner stays hidden when the instruments cache loads', async ({ page }) => {
    await mockChainQuotes(page);
    await openNiftyChain(page);
    await expect(page.locator('.chain-row').first()).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('.oct-instruments-error')).toHaveCount(0);
  });

  test('strike row density: mobile gets real vertical padding, desktop a compact 0.3rem', async ({ page }) => {
    await mockChainQuotes(page);
    await openNiftyChain(page);
    await expect(page.locator('.chain-row').first()).toBeVisible({ timeout: 10_000 });
    const cell = await page.locator('.chain-row > td').first().evaluate((el) => {
      const cs = getComputedStyle(el);
      return { paddingTop: parseFloat(cs.paddingTop), fontSize: parseFloat(getComputedStyle(el.closest('.chain-grid')).fontSize) };
    });
    const w = page.viewportSize()?.width ?? 1400;
    if (w <= 760) {
      expect(cell.paddingTop).toBeGreaterThan(2);
      // Mobile font-size override was removed (operator 2026-09-30): same --fs-md base as desktop.
      expect(cell.fontSize).toBeGreaterThanOrEqual(10);
    } else {
      // Desktop restores a compact 0.3rem row padding (post-2026-10-24 divider reversal).
      expect(cell.paddingTop).toBeCloseTo(4.8, 0);
    }
  });
});
