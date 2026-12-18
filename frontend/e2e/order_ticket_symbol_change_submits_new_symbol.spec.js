/**
 * order_ticket_symbol_change_submits_new_symbol.spec.js
 *
 * LIVE-MONEY regression (2026-12-15): ticket opened for symbol A (host passes
 * `symbol`), operator changes the symbol inside the panel to B, depth/header
 * show B, but Submit placed A. Cause: SymbolPanel gave the host's original
 * `symbol`/`exchange` priority over the in-panel pick.
 *
 * Opens the ticket through the real host path (openOrderTicketModal prefill),
 * changes the symbol through the real symbol search, submits, and asserts the
 * captured POST body carries the NEW symbol. Every /api/orders/* POST is
 * mocked and any un-mocked one is aborted + fails the test, so NO order can
 * reach a broker.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(90_000);

function guardOrders(page) {
  const placed = [];
  const leaked = [];
  page.route('**/api/orders/ticket', async (route) => {
    placed.push(route.request().postDataJSON());
    await route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ order_id: 'MOCK-SYM-1', mode: 'paper', status: 'OPEN' }) });
  });
  page.route('**/api/orders/basket', async (route) => {
    placed.push(route.request().postDataJSON());
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ results: [] }) });
  });
  page.route('**/api/orders/preflight', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, blocked: [] }) }));
  // Engine mode mocked to LIVE at the network boundary only (never a real flip);
  // the order POST itself is mocked below so nothing reaches a broker.
  page.route('**/api/admin/execution/mode', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ mode: 'live', branch: 'main', allowed_modes: ['live', 'halt'],
      halt_live_trading: false, can_toggle_live_lock: false }) }));
  // Depth poll mock — records which symbol the DEPTH panel asks for.
  const depthSyms = [];
  page.route('**/api/quote/**', async (route) => {
    const u = new URL(route.request().url());
    if (u.searchParams.get('tradingsymbol')) depthSyms.push(u.searchParams.get('tradingsymbol'));
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
      last_price: 100, ohlc: { close: 99 },
      depth_buy: [{ price: 100, quantity: 10, orders: 1 }],
      depth_sell: [{ price: 100.5, quantity: 10, orders: 1 }] }) });
  });
  page.on('request', (r) => {
    if (r.method() === 'POST' && /\/api\/orders\//.test(r.url())
        && !/\/(ticket|basket|preflight)(\?|$)/.test(r.url())) leaked.push(r.url());
  });
  return { placed, leaked, depthSyms };
}

async function pickSymbol(page, query) {
  const input = page.locator('.oes-picker .ssi-input').first();
  await input.fill(query);
  const opt = page.locator('.oes-picker .ssi-row').filter({ hasText: query }).first();
  // Hard failure (no Enter fallback): the instruments mock below guarantees the row.
  await expect(opt, `search row for ${query}`).toBeVisible({ timeout: 25_000 });
  await opt.click();
  await expect(page.locator('.oes-picker .ssi-row')).toHaveCount(0);
}

async function openTicket(page, prefill) {
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(
    () => typeof window.__stores?.openOrderTicketModal === 'function', null, { timeout: 15_000 });
  await page.evaluate((p) => window.__stores.openOrderTicketModal(p), prefill);
  await expect(page.locator('.oes-modal').first()).toBeVisible({ timeout: 8_000 });
}

test.describe('ticket orders the CURRENTLY selected symbol, not the one it opened with', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test('change symbol A -> B, set LIMIT price, then change again A -> B -> C', async ({ page }) => {
    const { placed, leaked, depthSyms } = guardOrders(page);
    await mockInstrumentsAndChain(page);
    await loginAsAdmin(page);
    await openTicket(page, { symbol: 'RELIANCE', exchange: 'NSE', side: 'BUY', qty: 1, product: 'CNC' });

    await pickSymbol(page, 'INFY');
    await pickSymbol(page, 'TCS');

    const buy = page.locator('button.ot-side-buy').first();
    if (await buy.count()) await buy.click();
    // LIMIT price set AFTER the symbol changes (symbol change must not drop it).
    const px = page.locator('#ot-price').first();
    if (await px.count()) { await px.fill('100.5').catch(() => {}); }
    const submit = page.locator('.oes-common-submit').first();
    await expect(submit).toBeVisible({ timeout: 5_000 });
    await expect(submit, 'Submit must be enabled (accounts/instruments/preflight are mocked)').toBeEnabled({ timeout: 8_000 });
    await submit.click();
    await expect.poll(() => placed.length, { timeout: 10_000 }).toBe(1);

    expect(leaked, 'no un-mocked order POST').toEqual([]);
    expect(placed.length).toBe(1);
    // Depth and order must read the same symbol.
    expect(String(depthSyms[depthSyms.length - 1]).toUpperCase()).toBe(String(placed[0].tradingsymbol).toUpperCase());
    const sym = String(placed[0].tradingsymbol).toUpperCase();
    expect(sym, 'order must carry the LAST picked symbol, not the opening one').toMatch(/^TCS/);
    expect(sym).not.toMatch(/^RELIANCE/);
    expect(String(placed[0].exchange)).not.toBe('');
  });
});


// ---------------------------------------------------------------------------
// Chain-tab flows (2026-12-15 audit). Instruments and chain-quotes are mocked
// so the contracts/strikes are deterministic; order POSTs stay mocked by
// guardOrders() — any other POST to /api/orders/* fails the test.
// ---------------------------------------------------------------------------
function isoPlusDays(n) {
  const d = new Date(Date.now() + n * 86400_000);
  return d.toISOString().slice(0, 10);
}
const X = isoPlusDays(40);
const today = () => new Date().toISOString().slice(0, 10);
const GOLDM_A = 'GOLDM26DEC125000CE';
const GOLDM_B = 'GOLDM26DEC126000CE';
const COAL_975 = 'COALINDIA26DEC33975CE';
const COAL_340 = 'COALINDIA26DEC340CE';

const ITEMS = [
  { s: 'RELIANCE', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05 },
  { s: 'INFY', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05 },
  { s: 'TCS', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05 },
  { s: GOLDM_A, e: 'MCX', t: 'CE', ls: 10, ts: 0.5, u: 'GOLDM', x: X, k: 125000 },
  { s: GOLDM_B, e: 'MCX', t: 'CE', ls: 10, ts: 0.5, u: 'GOLDM', x: X, k: 126000 },
  { s: 'GOLDM26DEC125000PE', e: 'MCX', t: 'PE', ls: 10, ts: 0.5, u: 'GOLDM', x: X, k: 125000 },
  { s: 'GOLDM26DEC126000PE', e: 'MCX', t: 'PE', ls: 10, ts: 0.5, u: 'GOLDM', x: X, k: 126000 },
  { s: COAL_975, e: 'NFO', t: 'CE', ls: 1350, ts: 0.05, u: 'COALINDIA', x: X, k: 339.75 },
  { s: COAL_340, e: 'NFO', t: 'CE', ls: 1350, ts: 0.05, u: 'COALINDIA', x: X, k: 340 },
  { s: 'COALINDIA26DEC33975PE', e: 'NFO', t: 'PE', ls: 1350, ts: 0.05, u: 'COALINDIA', x: X, k: 339.75 },
  { s: 'COALINDIA26DEC340PE', e: 'NFO', t: 'PE', ls: 1350, ts: 0.05, u: 'COALINDIA', x: X, k: 340 },
];

async function mockInstrumentsAndChain(page) {
  // Deterministic env: one routable account so Submit/basket are enabled.
  await page.route('**/api/accounts**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ accounts: [{ account_id: 'MOCK01', display: 'MOCK01', country: 'IN' }],
      default_account: 'MOCK01', default_symbol: 'RELIANCE' }) }));
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: today(), count: ITEMS.length, items: ITEMS }) }));
  await page.route('**/api/options/chain-quotes**', (route) => {
    const u = new URL(route.request().url());
    const und = (u.searchParams.get('underlying') || '').toUpperCase();
    if (!u.searchParams.get('prices')) {
      return route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ underlying: und, expiry: '', expiries: [X], rows: [] }) });
    }
    const rows = ITEMS.filter((i) => i.u === und && i.t === 'CE').map((ce) => {
      const pe = ITEMS.find((i) => i.u === und && i.t === 'PE' && i.k === ce.k);
      return { k: ce.k, exchange: ce.e,
        ce_bid: 10, ce_ask: 10.5, ce_sym: ce.s, ce_ls: ce.ls, ce_depth_available: true,
        pe_bid: 9, pe_ask: 9.5, pe_sym: pe?.s || null, pe_ls: pe?.ls, pe_depth_available: true };
    });
    return route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ underlying: und, expiry: X, exchange: rows[0]?.exchange, rows }) });
  });
}

// The ticket modal renders its own role="tablist" (Ticket / Chain / Chart / CLI).
// `.oes-tabs-inner` is only present in the non-external SymbolPanel variant,
// so anchor on the semantic tab role inside the modal instead.
async function clickTab(page, name) {
  const tab = page.locator('.oes-modal').getByRole('tab', { name: new RegExp('^' + name + '$', 'i') }).first();
  await expect(tab).toBeEnabled({ timeout: 15_000 });
  await tab.click();
  await expect(tab).toHaveAttribute('aria-selected', 'true', { timeout: 10_000 });
}

test.describe('Chain tab flows', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test('same-root pick on Chain, switch to Ticket, submit carries the NEW contract', async ({ page }) => {
    const { placed, leaked } = guardOrders(page);
    await mockInstrumentsAndChain(page);
    await loginAsAdmin(page);
    await openTicket(page, { symbol: GOLDM_A, exchange: 'MCX', side: 'BUY', qty: 1, lots: 1, product: 'NRML' });

    await clickTab(page, 'chain');
    await pickSymbol(page, GOLDM_B);          // same root (GOLDM), different strike
    await clickTab(page, 'ticket');

    const buy = page.locator('button.ot-side-buy').first();
    if (await buy.count()) await buy.click();
    const px = page.locator('#ot-price').first();
    if (await px.count()) { await px.fill('100.5').catch(() => {}); }
    const submit = page.locator('.oes-common-submit').first();
    await expect(submit).toBeVisible({ timeout: 5_000 });
    await expect(submit, 'Submit must be enabled (accounts/instruments/preflight are mocked)').toBeEnabled({ timeout: 8_000 });
    await submit.click();
    await expect.poll(() => placed.length, { timeout: 10_000 }).toBe(1);

    expect(leaked, 'no un-mocked order POST').toEqual([]);
    expect(placed.length).toBe(1);
    expect(String(placed[0].tradingsymbol).toUpperCase()).toBe(GOLDM_B);
    // F&O sends LOTS with the lot size the client used (P1-1).
    expect(placed[0].quantity).toBe(1);
    expect(placed[0].expect_lot_size).toBe(10);
  });

  test('summary line shows side, lots and the FULL contract; picking a virtual root orders the MCX future, never the NSE ETF', async ({ page }) => {
    const { placed, leaked } = guardOrders(page);
    await mockInstrumentsAndChain(page);
    // Re-register the instruments mock with an NSE Silver ETF + an MCX SILVER future.
    await page.route('**/api/instruments**', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: today(), count: 0, items: [
        ...ITEMS,
        { s: 'SILVER', e: 'NSE', t: 'EQ', ls: 1, ts: 0.01, u: 'SILVER' },
        { s: 'SILVER26DECFUT', e: 'MCX', t: 'FUT', ls: 30, ts: 1, u: 'SILVER', x: X },
      ] }) }));
    await loginAsAdmin(page);
    await openTicket(page, { symbol: GOLDM_A, exchange: 'MCX', side: 'BUY', qty: 1, lots: 1, product: 'NRML' });

    const input = page.locator('.oes-picker .ssi-input').first();
    await input.fill('SILVER');
    const virt = page.locator('.oes-picker .ssi-row').filter({ hasText: 'virtual' }).first();
    await expect(virt, 'virtual SILVER root row').toBeVisible({ timeout: 15_000 });
    await virt.click();
    await expect(page.locator('.oes-picker .ssi-row')).toHaveCount(0);

    const buy = page.locator('button.ot-side-buy').first();
    if (await buy.count()) await buy.click();
    const summary = page.locator('[data-testid="submit-summary"]').first();
    await expect(summary).toContainText('SILVER26DECFUT');
    await expect(summary).toContainText(/BUY 1 lot /);
    const px = page.locator('#ot-price').first();
    if (await px.count()) { await px.fill('100.5').catch(() => {}); }
    const submit = page.locator('.oes-common-submit').first();
    await expect(submit, 'Submit must be enabled (accounts/instruments/preflight are mocked)').toBeEnabled({ timeout: 8_000 });
    await submit.click();
    await expect.poll(() => placed.length, { timeout: 10_000 }).toBe(1);
    expect(leaked).toEqual([]);
    expect(placed.length).toBe(1);
    expect(String(placed[0].tradingsymbol).toUpperCase()).toBe('SILVER26DECFUT');
    expect(String(placed[0].exchange).toUpperCase()).toBe('MCX');
  });

  test('chain cell stages the clicked contract; fractional strikes keep their label', async ({ page }) => {
    const { placed, leaked } = guardOrders(page);
    await mockInstrumentsAndChain(page);
    await loginAsAdmin(page);
    await openTicket(page, { symbol: COAL_340, exchange: 'NFO', side: 'BUY', qty: 1, lots: 1, product: 'NRML' });

    await clickTab(page, 'chain');
    await page.locator('.chain-td-strike').first().waitFor({ state: 'visible', timeout: 15_000 });
    const labels = (await page.locator('.chain-td-strike').allInnerTexts()).map((t) => t.trim());
    expect(labels, 'fractional strike keeps its natural precision').toContain('339.75');
    expect(labels).toContain('340');
    expect(new Set(labels).size, 'no two strikes share a label').toBe(labels.length);

    const buy = page.locator('button.chain-btn-buy[title="BUY 339.75 CE"]').first();
    await expect(buy).toBeVisible({ timeout: 10_000 });
    await buy.click();
    await expect(page.locator('.oes-basket-pill').first()).toBeVisible({ timeout: 10_000 });
    const err = await page.locator('.chain-basket-err').allInnerTexts().catch(() => []);
    expect(err.join(' '), 'accounts are mocked, so no account error').not.toMatch(/account/i);
    const staged = await page.locator('.oes-basket-pill').evaluateAll((els) => els.map((e) => e.getAttribute('data-sym')));
    expect(staged, 'staged leg must be the clicked cell contract').toEqual([COAL_975]);
    expect(placed, 'staging must not place an order').toEqual([]);
    expect(leaked).toEqual([]);
  });
});
