/**
 * country_scope_pulse_perf_derivatives.spec.js — Wave 2 country scope on
 * MarketPulse / PerformancePage / Derivatives. Source-structure assertions
 * (repo norm) + best-effort live DOM checks (IN default, rows unchanged).
 */
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import path from 'path';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const DIR = import.meta.dirname ?? new URL('.', import.meta.url).pathname;
const rd = (p) => readFileSync(path.resolve(DIR, '../src', p), 'utf-8');

test.describe('country scope wave 2 — structure', () => {
  const mp = rd('lib/MarketPulse.svelte');
  test('MarketPulse: CountrySelect beside both account pickers, same gate', () => {
    expect((mp.match(/<CountrySelect \/>/g) || []).length).toBe(2);
    const gate = /\{#if accountPicker && availableAccounts\.length > 0\}[\s\S]{0,200}<div class="mp-head-acct">\s*<CountrySelect \/>/g;
    expect((mp.match(gate) || []).length).toBe(2);
  });
  test('MarketPulse: display-level filter only, aggregates source untouched', () => {
    expect(mp).toMatch(/inC\(acct\) && \(allow === null/);
    expect(mp).toMatch(/_pickerAccounts\.map/);
    expect(mp).not.toMatch(/portfolioStore[^\n]*countryScope/);
    // no forced refresh tied to country scope
    expect(mp).not.toMatch(/countryScope[^\n]*refreshCells/);
  });
  const pp = rd('lib/PerformancePage.svelte');
  test('PerformancePage: CountrySelect precedes page-level AccountMultiSelect', () => {
    const c = pp.indexOf('<CountrySelect');
    const a = pp.indexOf('<AccountMultiSelect');
    expect(c).toBeGreaterThan(-1);
    expect(a).toBeGreaterThan(c);
    expect(pp).toMatch(/_keepAcct[\s\S]{0,400}_countryNarrowed\(\)/);
    expect(pp).toMatch(/untrack\(\(\) => accounts\)/);
  });
  const dv = rd('routes/(algo)/admin/derivatives/+page.svelte');
  test('Derivatives: CountrySelect in .opt-picker before opt-acct; no new grid tracks', () => {
    const c = dv.indexOf('<CountrySelect');
    expect(c).toBeGreaterThan(dv.indexOf('<div class="opt-picker mb-3">'));
    expect(c).toBeLessThan(dv.indexOf('id="opt-acct"'));
    expect(dv).toMatch(/filterAccountsByCountry\(accountChoices/);
    expect(dv).toMatch(/countryForExchange\(it\.e\)/);
  });
  test('Derivatives anchor quote keys derive exchange from the anchor (no NCO borrow)', () => {
    // The two anchor pushes moved into the shared buildUnderlyingSpotPairs
    // (resolveUnderlying.js), which keys each anchor on its OWN exchange.
    expect(dv).toContain('buildUnderlyingSpotPairs(');
    expect(rd('lib/data/resolveUnderlying.js')).toContain('anchorQuoteKey(');
    expect(dv).not.toMatch(/\$\{exch\}:\$\{_anchor\}/);
    expect(dv).not.toMatch(/\$\{r\?\.exchange \|\| 'MCX'\}:\$\{anchor\}/);
  });
  test('accounts.js keeps per-account country (default IN)', () => {
    const ac = rd('lib/data/accounts.js');
    expect(ac).toMatch(/accountsListStore/);
    expect(ac).toMatch(/country: String\(a\?\.country \|\| 'IN'\)/);
  });
});

test.describe('country scope wave 2 — live', () => {
  test('pulse: Positions + Holdings headers each carry CountrySelect (IN)', async ({ page, request }) => {
    test.setTimeout(90_000);
    let tok = null;
    for (const user of ['ambore', 'rambo']) {
      const r = await request.post(`${BASE}/api/auth/login`, { data: { username: user, password: process.env.PLAYWRIGHT_PASS || 'admin1234' } });
      if (r.ok()) { tok = (await r.json()).access_token ?? null; break; }
    }
    test.skip(!tok, 'no auth token available');
    await page.context().addInitScript((t) => sessionStorage.setItem('ramboq_token', t), tok);
    await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${tok}` });
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });
    const picks = page.locator('.mp-head-acct [data-testid="country-select"] .rbq-select-trigger');
    await expect(picks.first()).toBeVisible({ timeout: 30_000 });
    expect(await picks.count()).toBe(2);
    await expect(picks.first()).toContainText('IN');
    await expect(picks.nth(1)).toContainText('IN');
  });
  for (const [route, label] of [['/performance', 'performance'], ['/admin/derivatives', 'derivatives']]) {
    test(`${label}: CountrySelect shows IN`, async ({ page }) => {
      await page.goto(`${BASE}${route}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
      const cs = page.locator('[data-testid="country-select"] .rbq-select-trigger').first();
      await expect(cs).toBeVisible({ timeout: 20_000 });
      await expect(cs).toContainText('IN');
    });
  }
});
