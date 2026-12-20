/**
 * exchange_registry_frontend_switch.spec.js
 *
 * Sprint 1 of docs/audits/BACKLOG_COUNTRY_CODE_EXCHANGE.md — frontend half.
 * Covers three surfaces that switched from a hand-typed exchange list to
 * `frontend/src/lib/generated/exchanges.json` (generated from the backend's
 * new `backend/shared/exchanges.py` registry):
 *
 *   1. SymbolPanel.svelte's exchange filter Select (`.oes-exch-filter`) —
 *      widened from "All" + 5 (NSE/BSE/NFO/MCX/NCO) to "All" + all 8
 *      registered exchanges (adds BFO, CDS, BCD). This is a deliberate
 *      widening, not a regression — the prior 5-exchange list was itself
 *      stale drift (same class of bug the backend registry's own docstring
 *      documents for `instruments.py`'s old `_EXCHANGES`).
 *   2. The admin Settings page's `GATE_EXCHANGES` grouping (used only to
 *      populate the exchange-schedule-override form's checkbox list once a
 *      gate is picked) — now derived from the registry's equity/commodity
 *      segment split instead of a literal that omitted BCD (NSE gate) and
 *      NCO (MCX gate).
 *   3. `frontend/src/lib/order/OrderKnobsRow.svelte` + its call site in
 *      `OrderTicket.svelte` — dead `exchange`/`onExchangeChange`/
 *      `exchangeOptions` prop plumbing (left behind when the in-ticket
 *      Exchange Select was deleted in commit `271713dde`) is removed. This
 *      is pure dead-code cleanup: `OrderTicket.svelte`'s own internal
 *      `_exchange`/`exchangeOptions` derivation — load-bearing for order
 *      submission and market-hours checks — is untouched, so a real order
 *      must still submit correctly.
 *
 * Static source-scan assertions are the primary, deterministic coverage
 * here (no live server dependency, matches this repo's own convention —
 * see chain_symbol_expiry_merge.spec.js and
 * order_ticket_row_height_and_palette.spec.js for precedent). The `live:`
 * tests exercise the real rendered Select / order flow against a running
 * dev server and are best-effort in a sandbox with no server available.
 */

import { futSymbol } from './fixtures/draftsMock.js';
import { mockChainInstruments } from './fixtures/chainInstruments.js';
import { mockTicketEnv, submitUntilSent } from './fixtures/ticketEnv.js';

const NIFTY_SYM = futSymbol('NIFTY');
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import path from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const DIR = import.meta.dirname ?? new URL('.', import.meta.url).pathname;

const SYMBOL_PANEL_PATH = path.resolve(DIR, '../src/lib/SymbolPanel.svelte');
const SETTINGS_PAGE_PATH = path.resolve(DIR, '../src/routes/(algo)/admin/settings/+page.svelte');
const ORDER_TICKET_PATH = path.resolve(DIR, '../src/lib/order/OrderTicket.svelte');
const ORDER_KNOBS_ROW_PATH = path.resolve(DIR, '../src/lib/order/OrderKnobsRow.svelte');
const EXCHANGES_JSON_PATH = path.resolve(DIR, '../src/lib/generated/exchanges.json');

const EXCHANGE_REGISTRY = JSON.parse(readFileSync(EXCHANGES_JSON_PATH, 'utf-8'));

// ──────────────────────────────────────────────────────────────────
// 1. SymbolPanel.svelte — exchange filter reads from the generated artifact
// ──────────────────────────────────────────────────────────────────

test.describe('SymbolPanel.svelte — exchange filter sourced from exchanges.json', () => {
  let panelSrc = '';
  test.beforeAll(() => { panelSrc = readFileSync(SYMBOL_PANEL_PATH, 'utf-8'); });

  test('imports the generated registry and no longer hardcodes the stale 5-exchange list', () => {
    // Country-scope rework: the registry is read via countryMath.js
    // (which imports exchanges.json), not imported in SymbolPanel directly.
    expect(panelSrc).toMatch(/exchangesForCountry[\s\S]{0,80}\$lib\/data\/countryMath\.js/);
    // The old literal options block (All, NSE, BSE, NFO, MCX, NCO — no
    // BFO/CDS/BCD) must be gone.
    expect(panelSrc).not.toMatch(/\{\s*value:\s*'NSE',\s*label:\s*'NSE'\s*\}[\s\S]{0,40}\{\s*value:\s*'BSE'/);
  });

  test('.oes-exch-filter Select options are built from exchangeRegistry.all_exchanges', () => {
    const idx = panelSrc.indexOf('class="oes-exch-filter"');
    expect(idx, '.oes-exch-filter not found').toBeGreaterThan(-1);
    const block = panelSrc.slice(idx, idx + 600);
    expect(block).toMatch(/value:\s*'ALL'/);
    expect(block).toMatch(/_scopedExchanges\.map/);
  });

  test('live: exchange filter dropdown shows "All" plus all 8 registered exchanges', async ({ page }) => {
    await page.goto(`${BASE}/orders`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    const trigger = page.locator('.oes-exch-filter .rbq-select-trigger').first();
    await expect(trigger).toBeVisible({ timeout: 15_000 });
    await trigger.click();
    const options = page.locator('.oes-exch-filter .rbq-select-option-label');
    await expect(options.first()).toBeVisible({ timeout: 10_000 });
    const texts = (await options.allTextContents()).map((t) => t.trim());
    expect(texts).toEqual(['All', ...EXCHANGE_REGISTRY.all_exchanges]);
    expect(texts.length).toBe(9); // 'All' + 8 registered exchanges
  });
});

// ──────────────────────────────────────────────────────────────────
// 2. admin/settings +page.svelte — GATE_EXCHANGES derived from the registry
// ──────────────────────────────────────────────────────────────────

test.describe('admin settings — GATE_EXCHANGES derived from exchanges.json', () => {
  let settingsSrc = '';
  test.beforeAll(() => { settingsSrc = readFileSync(SETTINGS_PAGE_PATH, 'utf-8'); });

  test('imports the generated registry and GATE_EXCHANGES is derived, not a hand-typed literal', () => {
    expect(settingsSrc).toMatch(/import\s+exchangeRegistry\s+from\s+'\$lib\/generated\/exchanges\.json'/);
    // Old literal (missing BCD under NSE, missing NCO under MCX) is gone.
    expect(settingsSrc).not.toMatch(/NSE:\s*\['NSE',\s*'BSE',\s*'NFO',\s*'BFO',\s*'CDS'\]/);
    expect(settingsSrc).not.toMatch(/MCX:\s*\['MCX'\]/);
    const gateIdx = settingsSrc.indexOf('const GATE_EXCHANGES');
    expect(gateIdx, 'GATE_EXCHANGES declaration not found').toBeGreaterThan(-1);
    const gateEndIdx = settingsSrc.indexOf('});', gateIdx);
    const gateBlock = settingsSrc.slice(gateIdx, gateEndIdx + 3);
    expect(gateBlock).toMatch(/exchangeRegistry/);
  });

  test('live: GATE_EXCHANGES now includes BCD (equity/NSE gate) and NCO (commodity/MCX gate)', async ({ page }) => {
    test.skip(!process.env.PLAYWRIGHT_RUN_ADMIN_SETTINGS, 'requires admin login + /admin/settings; run explicitly with PLAYWRIGHT_RUN_ADMIN_SETTINGS=1');
    await loginAsAdmin(page);
    await page.goto(`${BASE}/admin/settings`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    const addBtn = page.getByRole('button', { name: /\+ Add Override/i }).first();
    await expect(addBtn).toBeVisible({ timeout: 15_000 });
    await addBtn.click();
    const checkboxes = page.locator('label:has(input[type="checkbox"]) span.font-mono');
    await expect(checkboxes.first()).toBeVisible({ timeout: 10_000 });
    const exchanges = (await checkboxes.allTextContents()).map((t) => t.trim());
    // Default gate is NSE — must now include BCD.
    expect(exchanges).toEqual(expect.arrayContaining(['NSE', 'BSE', 'NFO', 'BFO', 'CDS', 'BCD']));
  });
});

// ──────────────────────────────────────────────────────────────────
// 3. OrderKnobsRow.svelte / OrderTicket.svelte — dead exchange plumbing removed
// ──────────────────────────────────────────────────────────────────

test.describe('OrderKnobsRow.svelte — dead exchange props removed', () => {
  let knobsSrc = '';
  let ticketSrc = '';
  test.beforeAll(() => {
    knobsSrc = readFileSync(ORDER_KNOBS_ROW_PATH, 'utf-8');
    ticketSrc = readFileSync(ORDER_TICKET_PATH, 'utf-8');
  });

  test('OrderKnobsRow.svelte no longer destructures exchange/onExchangeChange/exchangeOptions props', () => {
    // Scope to the actual $props() destructuring block — the removal's
    // own explanatory comment legitimately still NAMES these three
    // identifiers in prose (history of what was removed and why), so a
    // whole-file absence check would false-fail on that comment.
    const propsIdx = knobsSrc.indexOf('let {');
    expect(propsIdx, '$props() destructuring block not found').toBeGreaterThan(-1);
    const propsEndIdx = knobsSrc.indexOf('} = $props();', propsIdx);
    const propsBlock = knobsSrc.slice(propsIdx, propsEndIdx + '} = $props();'.length);
    expect(propsBlock).not.toMatch(/\bexchange\s*,/);
    expect(propsBlock).not.toMatch(/onExchangeChange/);
    expect(propsBlock).not.toMatch(/exchangeOptions/);
    // Still-live props must remain.
    expect(propsBlock).toMatch(/type\s*=\s*\$bindable\(\)/);
    expect(propsBlock).toMatch(/product\s*=\s*\$bindable\(\)/);
    expect(propsBlock).toMatch(/variety\s*=\s*\$bindable\(\)/);
    expect(propsBlock).toMatch(/brokerCaps\s*=\s*null/);
  });

  test('OrderTicket.svelte no longer passes exchange/onExchangeChange/exchangeOptions to <OrderKnobsRow>', () => {
    const idx = ticketSrc.indexOf('<OrderKnobsRow');
    expect(idx, '<OrderKnobsRow call site not found').toBeGreaterThan(-1);
    const closeIdx = ticketSrc.indexOf('/>', idx);
    const callBlock = ticketSrc.slice(idx, closeIdx + 2);
    expect(callBlock).not.toMatch(/onExchangeChange/);
    expect(callBlock).not.toMatch(/exchangeOptions/);
    expect(callBlock).not.toMatch(/\bexchange=\{_exchange\}/);
    // Still-live bindings must remain on the call site.
    expect(callBlock).toMatch(/bind:type=\{_type\}/);
    expect(callBlock).toMatch(/bind:product=\{_product\}/);
    expect(callBlock).toMatch(/bind:variety=\{_variety\}/);
    expect(callBlock).toMatch(/\{productOptions\}/);
    expect(callBlock).toMatch(/brokerCaps=\{_brokerCaps\}/);
  });

  test("OrderTicket.svelte's own internal _exchange/exchangeOptions derivation is untouched (still load-bearing)", () => {
    // _exchange local state and the exchangeOptions $derived must still
    // exist — only the pass-through to OrderKnobsRow was dead.
    expect(ticketSrc).toMatch(/let _exchange = \$state\(/);
    expect(ticketSrc).toMatch(/const exchangeOptions = \$derived\.by\(/);
    // Submission payload still resolves exchange via the same fallback
    // chain this fix's own comment documents.
    // 2026-12: the chain is ONE derived `_effExchange` expression that
    // yields '' when unresolved (no silent NFO default) and blocks submit.
    expect(ticketSrc).toMatch(/const _effExchange = \$derived\(String\(_exchange \|\| _resolvedExchange \|\| exchange \|\| ''\)\.toUpperCase\(\)\)/);
    expect(ticketSrc).toMatch(/exchange:\s*_effExchange,/);
    expect(ticketSrc).not.toMatch(/exchange:\s*_exchange \|\| _resolvedExchange \|\| exchange \|\| 'NFO'/);
  });

  test('live: a real NIFTY order submits with the correct exchange+product in the POST body after the OrderKnobsRow cleanup', async ({ page }) => {
    // Reuses the exact pattern order_ticket_exchange_submit_payload.spec.js
    // already established for "does the ticket still submit the right
    // exchange/product" — mock the mode endpoint, mock the order POST,
    // search for a REAL current contract (NIFTY26DECFUT — today's front
    // month; the sibling spec's own NIFTY26OCTFUT/CRUDEOIL26NOVFUT
    // literals have since expired, confirmed independently stale and
    // unrelated to this change via a git-stash A/B on this exact repro),
    // set MARKET to skip the limit-price gate, and submit for real.
    const consoleErrors = [];
    page.on('pageerror', (e) => consoleErrors.push(String(e)));

    let capturedBody = null;
    await page.route('**/api/admin/execution/mode', async (route) => {
      if (route.request().method() === 'GET') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ mode: 'paper', branch: 'dev', allowed_modes: ['idle', 'sim', 'replay', 'paper', 'shadow'] }),
        });
      } else {
        await route.continue();
      }
    });
    await page.route('**/api/orders/ticket', async (route) => {
      capturedBody = route.request().postDataJSON();
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ order_id: '12345', mode: 'paper', status: 'COMPLETE', detail: 'ok' }),
      });
    });

    await loginAsAdmin(page);
    // Deterministic instrument master + depth/account env (the real master is slow on a shared dev box).
    await mockChainInstruments(page);
    await mockTicketEnv(page);
    // Pre-resolve the real near-month NIFTY future through the URL (the /orders
    // supported prefill) instead of the typeahead, which depends on the cold
    // instrument master; the cleanup under test is the knobs row, not search.
    await page.goto(`${BASE}/orders?symbol=${NIFTY_SYM}&exchange=NFO`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    const ticketTab = page.locator('[role="tab"]').filter({ hasText: /ticket/i }).first();
    await page.locator('.bucket-card-entry').first().waitFor({ state: 'visible', timeout: 45_000 });
    if (await ticketTab.isVisible({ timeout: 1_500 }).catch(() => false)) await ticketTab.click();

    // Proves OrderKnobsRow still renders and functions correctly with
    // the dead exchange props removed — this is the real consumer of
    // `bind:type`/`bind:product`/`bind:variety`/`productOptions`/
    // `brokerCaps`, every one of which is still wired through.
    await expect(page.locator('#ot-type-sel')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#ot-product-sel')).toBeVisible();
    await expect(page.locator('#ot-variety-sel')).toBeVisible();
    await expect(page.locator('#ot-product-sel .rbq-select-label')).toHaveText('NRML', { timeout: 10_000 });

    // MARKET avoids the limit-price validation gate / depth-poll delay.
    const typeTrigger = page.locator('[aria-label="Order type"]').first();
    await typeTrigger.click();
    const marketOpt = page.locator('.rbq-select-option-label').filter({ hasText: /^MARKET$/ }).first();
    await marketOpt.click();
    await expect(typeTrigger).toContainText('MARKET', { timeout: 5_000 });

    const buyPill = page.locator('button.ot-side-buy').first();
    if (await buyPill.count() > 0 && await buyPill.isEnabled().catch(() => false)) {
      await buyPill.click();
    }

    // The submit control must be live once the ticket is complete. A disabled
    // submit is a real failure of the ticket under test, never a silent skip.
    const submitBtn = page.locator('.oes-common-submit, .ot-submit').first();
    await expect(submitBtn).toBeVisible({ timeout: 8_000 });
    await expect(submitBtn, 'submit enabled once the MARKET NIFTY ticket is complete').toBeEnabled({ timeout: 10_000 });
    // Submit runs an async preflight, may hit the cold lot-size guard, and may
    // open the LIVE-confirm overlay (Exchange closed → paper) — submitUntilSent
    // drives all three to the ticket POST.
    await submitUntilSent(page, submitBtn);
    await expect.poll(() => capturedBody, { timeout: 15_000 }).not.toBeNull();

    expect(capturedBody, 'order POST was never intercepted — submit did not fire').not.toBeNull();
    expect(capturedBody.tradingsymbol).toBe(NIFTY_SYM);
    expect(capturedBody.exchange).toBe('NFO');
    expect(capturedBody.product).toBe('NRML');
    expect(consoleErrors).toEqual([]);
  });
});
