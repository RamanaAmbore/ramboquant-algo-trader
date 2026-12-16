/**
 * Phase 1 (multi-account basket) + Phase 2 (auto profit target).
 *
 * Target: https://dev.ramboq.com  (PLAYWRIGHT_BASE_URL env).
 * Every order is force-downgraded to paper on the dev branch — safe
 * to exercise the full submit path.
 *
 * Run:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   npx playwright test e2e/orders_basket_target.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { mockChainInstruments, fixtureOption } from './fixtures/chainInstruments.js';

// ── Auth ──────────────────────────────────────────────────────────────────
const _USERS = ['ambore', 'rambo'];
const _PASS  = process.env.PLAYWRIGHT_PASS || 'admin1234';
let _cachedToken = process.env.PLAYWRIGHT_AUTH_TOKEN || null;
let _cachedUser  = null;

/**
 * Obtain a JWT once, inject it via initScript + extra headers, and
 * pre-seed the recent symbol so the /orders Chain tab is enabled.
 * Safe to call multiple times per test (idempotent after first run).
 */
async function authOnce(page) {
  if (!_cachedToken) {
    for (const user of _USERS) {
      for (const delay of [0, 20_000, 65_000]) {
        if (delay) await new Promise((r) => setTimeout(r, delay));
        const resp = await page.request.post('/api/auth/login', {
          data: { username: user, password: _PASS },
        });
        if (resp.ok()) {
          _cachedToken = (await resp.json()).access_token;
          _cachedUser  = user;
          break;
        }
        if (resp.status() !== 429) break;
      }
      if (_cachedToken) break;
    }
    if (!_cachedToken) throw new Error('authOnce: all login attempts failed');
  }

  // addInitScript fires before every navigation in this context.
  await page.context().addInitScript(({ tok, usr, sym }) => {
    sessionStorage.setItem('ramboq_token', tok);
    sessionStorage.setItem('ramboq_user', JSON.stringify({
      user_id: usr, username: usr, role: 'admin', display_name: usr,
    }));
    // Pre-seed the recent-symbol store so the Chain tab is pre-loaded on /orders.
    localStorage.setItem('ramboq.recent.symbol', sym);
  }, { tok: _cachedToken, usr: _cachedUser || 'rambo', sym: 'NIFTY' });

  await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${_cachedToken}` });
}

// ── Deterministic chain world (tests 1-3) ─────────────────────────────────
// The chain's + buttons are disabled without a live bid/ask ("No quote — price unknown"), the
// per-account margin strip needs two loaded broker accounts, and a basket submit is refused by
// dev's `idle` execution mode — all environmental. Tests 1-3 exercise the basket UI, so they get a
// mocked instrument master, chain-quotes ladder, accounts, basket/margin and basket endpoints.
const MOCK_ACCTS = ['ZG0790', 'ZJ6294'];
async function mockChainWorld(page) {
  await mockChainInstruments(page);
  const held = fixtureOption('NIFTY', 0, 24000, 'CE');
  const json = (body) => (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/accounts**', json({ accounts: MOCK_ACCTS.map((a) => ({ account_id: a, broker_id: 'zerodha_kite', country: 'IN' })) }));
  await page.route('**/api/admin/brokers**', json(MOCK_ACCTS.map((a) => ({ account: a, loaded: true }))));
  await page.route('**/api/options/chain-quotes**', json({
    underlying: 'NIFTY', expiry: held.x, exchange: 'NFO',
    rows: Array.from({ length: 161 }, (_, i) => 20000 + i * 50).map((k) => ({
      k: String(k),
      ce_sym: fixtureOption('NIFTY', 0, k, 'CE')?.s ?? `NIFTY-MOCK${k}CE`, ce_ls: 75, ce_bid: 120.5, ce_ask: 121, ce_depth_available: true,
      pe_sym: fixtureOption('NIFTY', 0, k, 'PE')?.s ?? `NIFTY-MOCK${k}PE`, pe_ls: 75, pe_bid: 85, pe_ask: 85.5, pe_depth_available: true,
    })),
  }));
  // The chain's spread gate asks the backend about each leg's real bid/ask before submit.
  await page.route('**/api/orders/spread-check**', json({ ok: true, spread_pct: 0.4, bid: 120.5, ask: 121, basis: 'mid' }));
  await page.route('**/api/orders/basket/margin**', (route) => {
    const groups = route.request().postDataJSON()?.groups || [];
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
      groups: groups.map((g) => ({ account: g.account, required: 50000, available: 400000, shortfall: 0, error: null })),
    }) });
  });
  await page.route(/\/api\/orders\/basket(\?.*)?$/, (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    const groups = route.request().postDataJSON()?.groups || [];
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
      groups: groups.map((g) => ({ account: g.account, results: (g.legs || []).map((_, i) => ({ status: 'OPEN', order_id: `MOCK-${i}` })) })),
    }) });
  });
}

// ── Helpers ───────────────────────────────────────────────────────────────

/** Returns all loaded broker account ids. */
async function getLoadedAccounts(page) {
  const r = await page.request.get('/api/admin/brokers');
  if (!r.ok()) return [];
  const rows = await r.json();
  return (Array.isArray(rows) ? rows : (rows.rows || []))
    .filter((b) => b.loaded)
    .map((b) => b.account);
}

/**
 * Navigate to /orders and wait for the page title.
 * Must be called AFTER authOnce so the initScript is registered.
 */
async function goOrders(page) {
  await page.goto('/orders');
  await page.waitForLoadState('domcontentloaded');
  await expect(page.locator('.page-title-chip', { hasText: /^Orders$/ }).first())
    .toBeVisible({ timeout: 15_000 });
}

/**
 * Ensure the Chain tab body is visible (chain grid has loaded).
 * On /orders the Chain tab is defaultTab so the grid renders immediately;
 * click the tab button only if not already active.
 */
async function ensureChainGridVisible(page) {
  // The Chain tab stays disabled until the picker resolves a real instrument, and the recent-symbol
  // localStorage seed alone no longer does that — pick NIFTY through the ticket's own picker.
  const symInput = page.locator('.ssi-input').first();
  await expect(symInput).toBeVisible({ timeout: 15_000 });
  await symInput.fill('NIFTY');
  const sugg = page.locator('.ssi-drop .ssi-row').first();
  await expect(sugg).toBeVisible({ timeout: 90_000 }); // first picker use loads the full instruments list
  await sugg.click({ force: true });
  await expect(page.locator('.oes-tabs button[role="tab"]').filter({ hasText: /chain/i }).first())
    .toBeEnabled({ timeout: 30_000 });
  const chainGrid = page.locator('.chain-td-ce').first();
  const alreadyVisible = await chainGrid.isVisible().catch(() => false);
  if (!alreadyVisible) {
    // Click the Chain tab if it's not active.
    const chainTab = page.locator('.oes-tabs button[role="tab"]').filter({ hasText: /chain/i }).first();
    if (await chainTab.count()) {
      const isActive = await chainTab.evaluate((el) => el.getAttribute('aria-selected') === 'true').catch(() => false);
      if (!isActive) await chainTab.click();
    }
  }
  await expect(chainGrid).toBeVisible({ timeout: 15_000 });
}

/** Click the first CE BUY ("+") button on any chain row. */
async function addFirstCeLeg(page) {
  const ceAddBtn = page.locator('.chain-td-ce .chain-btn-buy').first();
  await expect(ceAddBtn).toBeVisible({ timeout: 15_000 });
  await ceAddBtn.click();
  await expect(page.locator('.oes-basket-pill').first()).toBeVisible({ timeout: 5_000 });
}

/** Click the second CE BUY button (different strike from the first). */
async function addSecondCeLeg(page) {
  const ceAddBtns = page.locator('.chain-td-ce .chain-btn-buy');
  const count = await ceAddBtns.count();
  await ceAddBtns.nth(count > 1 ? 1 : 0).click();
}

// ── Config ────────────────────────────────────────────────────────────────
// Serial so tests share the module-level token cache and the
// auth context state is consistent. Test 1 uses test.fail() to
// report a defect without stopping the suite.
test.describe.configure({ mode: 'serial' });
test.setTimeout(90_000);

// ── Tests ─────────────────────────────────────────────────────────────────
test.describe('/orders — basket + target (Phase 1 + 2)', () => {

  // ── Test 1: multi-account basket margin strip ──────────────────────────
  // Fix 1 (commit 80d309c1): SymbolPanel.svelte now sends `transaction_type`
  // instead of `side` to /api/orders/basket/margin. Strip should render.
  test('1: multi-account basket shows .oes-basket-margin-strip with 2 rows', async ({ page }) => {
    await authOnce(page);
    await mockChainWorld(page);
    const loadedAccts = MOCK_ACCTS;

    await goOrders(page);
    await ensureChainGridVisible(page);

    // Add two CE legs with different accounts.
    await addFirstCeLeg(page);
    await addSecondCeLeg(page);

    const acct2 = loadedAccts[1];
    // The per-leg account chooser is the shared custom <Select> (button trigger + listbox of
    // `li[role=option]`), not a native <select>.
    const pillTriggers = page.locator('.oes-basket-pill-acct-wrap .rbq-select-trigger');
    await expect(pillTriggers.first(), 'per-leg account selector must render for a 2-account book').toBeVisible({ timeout: 10_000 });
    await pillTriggers.nth(Math.min(1, (await pillTriggers.count()) - 1)).click();
    await page.locator('.rbq-select-panel [role="option"]', { hasText: acct2 }).first().dispatchEvent('mousedown');

    // Defect: this will time out because fetchBasketMargin gets 400.
    // Expected fix: change `side: leg.side` → `transaction_type: leg.side`
    // in SymbolPanel.svelte's basket-margin fetch payload.
    const strip = page.locator('.oes-basket-margin-strip');
    await expect(strip).toBeVisible({ timeout: 8_000 });

    const rows = strip.locator('.bms-row');
    await expect(rows).toHaveCount(2, { timeout: 3_000 });
    await expect(rows.first().locator('.bms-k').first()).toContainText(/Req/i);
    await expect(rows.first().locator('.bms-v').first()).toContainText(/₹/);
  });

  // ── Test 2: single-account basket hides strip ──────────────────────────
  test('2: single-account basket hides margin strip, single pill or none', async ({ page }) => {
    await authOnce(page);
    await mockChainWorld(page);
    await goOrders(page);
    await ensureChainGridVisible(page);

    // Two legs — both on the shared (first) account.
    await addFirstCeLeg(page);
    await addSecondCeLeg(page);

    // Brief wait for the 500ms debounce.
    await page.waitForTimeout(700);

    // Per-account strip must be absent for single-account basket.
    const strip = page.locator('.oes-basket-margin-strip');
    const stripVisible = await strip.isVisible().catch(() => false);
    expect(
      stripVisible,
      `.oes-basket-margin-strip should be hidden for single-account basket (was visible=${stripVisible})`
    ).toBe(false);

    // The basket pills should be present (the basket itself is populated).
    await expect(page.locator('.oes-basket-pill').first()).toBeVisible({ timeout: 3_000 });
  });

  // ── Test 3: submit basket → sticky result + pills clear ───────────────
  // Fix 2 (commit 80d309c1): basket pills now carry an editable ₹-prefixed
  // limit input (.oes-basket-pill-limit). Fill each to "1.00" before submit
  // so the backend receives a valid limit price and places the paper order.
  test('3: submit basket → sticky result shows "placed" and basket pills clear', async ({ page }) => {
    await authOnce(page);
    await mockChainWorld(page);
    await goOrders(page);
    await ensureChainGridVisible(page);

    // Build a 2-leg basket.
    await addFirstCeLeg(page);
    await addSecondCeLeg(page);

    // Confirm pills visible before submit.
    const pills = page.locator('.oes-basket-pill');
    await expect(pills.first()).toBeVisible({ timeout: 5_000 });

    // Fix 2: fill the editable limit input on each basket pill before submit.
    const limitInputs = page.locator('.oes-basket-pill-limit');
    const limitCount = await limitInputs.count();
    for (let i = 0; i < limitCount; i++) {
      await limitInputs.nth(i).fill('1.00');
    }

    // Submit via the common-actions button (labelled "Submit (N)").
    const submitBtn = page.locator('.oes-common-submit').last();
    await expect(submitBtn).toBeVisible({ timeout: 5_000 });
    await expect(submitBtn).toBeEnabled({ timeout: 3_000 });
    await submitBtn.click();

    // On dev, every order is forced to paper. Sticky result appears.
    const stickyOk = page.locator('.oes-sticky-result-ok');
    await expect(stickyOk).toBeVisible({ timeout: 15_000 });
    await expect(stickyOk).toContainText(/placed/i);

    // Basket pills must be cleared.
    await expect(pills.first()).not.toBeVisible({ timeout: 5_000 });
  });

  // ── Test 4: placed order row has .log-chip-tp and .log-chip-basket ────
  test('4: placed order row has tp chip and basket chip in Order Activity', async ({ page }) => {
    await authOnce(page);

    // Dev's execution mode is shared state; in `idle` every manual ticket is refused (403) and that
    // refusal is the contract there — nothing is placed, so there is nothing to render in Order
    // Activity. Assert the refusal (mode gate fires before any symbol/account validation).
    const modeR0 = await page.request.get('/api/admin/execution/mode');
    if (modeR0.ok() && (await modeR0.json()).mode === 'idle') {
      const refused = await page.request.post('/api/orders/ticket', { data: {
        mode: 'paper', side: 'BUY', tradingsymbol: 'NIFTY26DEC24000CE', exchange: 'NFO',
        product: 'NRML', order_type: 'LIMIT', variety: 'regular', quantity: 1, price: 1.0,
      } });
      expect(refused.status(), 'idle mode must refuse manual tickets').toBe(403);
      return;
    }

    const loadedAccts = await getLoadedAccounts(page);
    expect(loadedAccts.length, 'at least one loaded broker account').toBeGreaterThan(0);

    // Fetch a NIFTY CE instrument.
    const instR = await page.request.get('/api/instruments');
    expect(instR.ok(), 'instruments endpoint').toBe(true);
    const niftyCes = ((await instR.json()).items || []).filter((x) => x.t === 'CE' && x.u === 'NIFTY');
    expect(niftyCes.length, 'NIFTY CE contracts in instruments').toBeGreaterThan(0);
    const opt = niftyCes[Math.floor(niftyCes.length / 2)];

    // Snapshot before placing.
    const snapR = await page.request.get('/api/orders/algo/recent?mode=paper&limit=200');
    const beforeIds = new Set(((snapR.ok() ? await snapR.json() : []) || []).map((o) => o.id));

    const basketTag = `ramboq-basket-test-${Date.now()}`;
    // v2 API (2026-07-08): qty is LOTS for F&O.
    const placeR = await page.request.post('/api/orders/ticket', {
      data: {
        mode: 'paper', side: 'BUY',
        tradingsymbol: opt.s, exchange: opt.e || 'NFO',
        product: 'NRML', order_type: 'LIMIT', variety: 'regular',
        quantity: 1, lot_size_hint: opt.ls || 50,
        price: 1.0, trigger_price: null,
        account: loadedAccts[0], basket_tag: basketTag,
      },
    });
    // Dev's execution mode is shared state; in `idle` every manual ticket is refused (403) and that
    // refusal is the contract there — nothing to render in Order Activity.
    const modeR = await page.request.get('/api/admin/execution/mode');
    if (modeR.ok() && (await modeR.json()).mode === 'idle') {
      expect(placeR.status(), 'idle mode must refuse manual tickets').toBe(403);
      return;
    }
    expect(placeR.ok(), `ticket POST returned ${placeR.status()}`).toBe(true);

    // Poll until the new AlgoOrder row appears.
    let newRow = null;
    for (let i = 0; i < 10; i++) {
      await new Promise((r) => setTimeout(r, 1_500));
      const r2 = await page.request.get('/api/orders/algo/recent?mode=paper&limit=20');
      if (!r2.ok()) continue;
      newRow = (await r2.json() || []).find((o) => !beforeIds.has(o.id) && o.symbol === opt.s);
      if (newRow) break;
    }
    expect(newRow, 'AlgoOrder row must appear').toBeTruthy();

    await goOrders(page);

    // Switch to the Book tab in Order Activity.
    const bookTab = page.locator('.oc-tab--book').first();
    if (await bookTab.count()) await bookTab.click();

    // .log-chip-tp — default target is 30% → "tp:+30.0%".
    const tpChip = page.locator('.log-chip-tp').first();
    await expect(tpChip).toBeVisible({ timeout: 10_000 });
    await expect(tpChip).toContainText(/tp:/);

    // .log-chip-basket — must contain "basket:".
    const basketChip = page.locator('.log-chip-basket').first();
    await expect(basketChip).toBeVisible({ timeout: 5_000 });
    await expect(basketChip).toContainText(/basket:/i);
  });

  // ── Test 5: Target field in OrderTicket ──────────────────────────────
  // PARTIAL DEFECT: structural UI assertions (placeholder, % pill active,
  // toggle to ₹, set value, hint text) all pass. End-to-end submit fails
  // because the Order Ticket has no tradingsymbol pre-filled — the symbol
  // picker on /orders requires the operator to pick a symbol first, and the
  // test has no way to drive that via the UI without a real chain row click
  // first. The tp chip cannot be verified until the order is placed.
  // Expected fix: pre-fill symbol before switching to Order Ticket tab, or
  // expose a `?symbol=` URL param that the ticket reads on mount.
  // ── Test 5: the per-ticket Target row is gone ─────────────────────────
  // The Target % / ₹ row on the Order Ticket was removed (audit pass 6: `_targetMode/_targetPct/
  // _targetAbs` state deleted; the default target now comes from the algo.default_target_pct
  // setting server-side). It must not reappear as a second, divergent control.
  test('5: OrderTicket no longer renders a Target row (default target is server-side)', async ({ page }) => {
    await authOnce(page);
    await mockChainWorld(page);
    await goOrders(page);

    const ticketTab = page.locator('.oes-tabs button[role="tab"]').filter({ hasText: /^\s*ticket\s*$|order ticket/i }).first();
    await expect(ticketTab).toBeVisible({ timeout: 10_000 });
    await ticketTab.click();
    await expect(page.locator('.ot-footer').first()).toBeVisible({ timeout: 15_000 });

    await expect(page.locator('.ot-target-row')).toHaveCount(0);
    await expect(page.locator('#ot-target')).toHaveCount(0);
  });
});
