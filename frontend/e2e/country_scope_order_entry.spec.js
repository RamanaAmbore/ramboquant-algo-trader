/**
 * country_scope_order_entry.spec.js — country selector foundation + order entry.
 * Source-structure assertions (repo norm) plus a best-effort live DOM check.
 */
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import path from 'path';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const DIR = import.meta.dirname ?? new URL('.', import.meta.url).pathname;
const rd = (p) => readFileSync(path.resolve(DIR, '../src/lib', p), 'utf-8');
const REG = JSON.parse(rd('generated/exchanges.json'));

test.describe('country scope — structure', () => {
  const panel = rd('SymbolPanel.svelte');
  test('CountrySelect renders immediately left of the account Select', () => {
    const c = panel.indexOf('<CountrySelect');
    const a = panel.indexOf('class="oes-account-pick"');
    expect(c).toBeGreaterThan(-1);
    expect(a).toBeGreaterThan(c);
    expect(a - c).toBeLessThan(200);
  });
  test('account + exchange pickers are country-scoped; search gets the set', () => {
    expect(panel).toMatch(/_scopedAccounts\.map/);
    expect(panel).toMatch(/_scopedExchanges\.map/);
    expect(panel).toMatch(/exchangeFilter=\{_searchExchangeFilter\}/);
  });
  test('registry carries countries + exchange_meta for every exchange', () => {
    expect(REG.countries).toContain('IN');
    for (const e of REG.all_exchanges) expect(REG.exchange_meta[e]).toEqual({ country: 'IN', currency: 'INR' });
  });
  test('CountrySelect defaults via scope store, key ramboq.countryScope.v1', () => {
    expect(rd('CountrySelect.svelte')).toMatch(/aria|ariaLabel = 'Country'/);
    expect(rd('data/countryScope.svelte.js')).toMatch(/ramboq\.countryScope\.v1/);
    expect(rd('data/countryScope.svelte.js')).toMatch(/DEFAULT_COUNTRY/);
  });
  test('hardcoded exchange lists are gone', () => {
    expect(panel).not.toMatch(/\['NSE',\s*'BSE'\]\.includes/);
    const ot = rd('order/OrderTicket.svelte');
    expect(ot).not.toMatch(/return \['NSE', 'BSE'\]/);
    expect(ot).not.toMatch(/\['NFO', 'BFO', 'MCX', 'CDS'\]/);
    expect(ot).toMatch(/kindExchangeFallback/);
  });
  test('SymbolSearchInput accepts an array exchangeFilter', () => {
    expect(rd('SymbolSearchInput.svelte')).toMatch(/Array\.isArray\(exchangeFilter\)/);
  });
});

test.describe('country scope — live', () => {
  test('IN selected by default; exchange filter lists all 8 for IN', async ({ page }) => {
    await page.goto(`${BASE}/orders`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    const cs = page.locator('[data-testid="country-select"] .rbq-select-trigger').first();
    await expect(cs).toBeVisible({ timeout: 15_000 });
    await expect(cs).toContainText('IN');
    const t = page.locator('.oes-exch-filter .rbq-select-trigger').first();
    await t.click();
    const texts = (await page.locator('.oes-exch-filter .rbq-select-option-label').allTextContents()).map((x) => x.trim());
    expect(texts).toEqual(['All', ...REG.all_exchanges]);
  });
});
