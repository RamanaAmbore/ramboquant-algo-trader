/**
 * modal_stacking_regression.spec.js
 *
 * Regression test suite for overlay-nesting behavior — verifies that the
 * RamboQuant app's modal stacking (SymbolPanel → OrderTicket → Select
 * dropdown, OrderTimelineDrawer, fullscreen cards) correctly handles
 * Escape-key and backdrop-click events without closing ancestor overlays.
 *
 * Context: A prior real bug caused Escape to exit a parent full-screen
 * card while leaving a nested modal open underneath. This test suite
 * documents the CURRENT (fixed) behavior and ensures regressions are caught.
 *
 * Key nested overlay structures tested:
 *   - SymbolPanel (uses layerStack) → OrderTicket (delegates Escape via hostManagesEsc)
 *   - OrderTicket internals → Select dropdown (uses layerStack)
 *   - OrderTimelineDrawer (standalone, has own window listener + backdrop)
 *
 * The app's Escape coordination:
 *   - `layerStack.js` provides a shared capture-phase listener that enforces
 *     LIFO (Last In, First Out) dispatch: only the topmost registered layer
 *     reacts to Escape, via its own `onEscape` callback.
 *   - SymbolPanel, Select, ConfirmModal, and others register
 *     via `pushLayer(onEscape)`.
 *   - OrderTicket's own `window.addEventListener` is disabled when embedded
 *     in SymbolPanel (via `hostManagesEsc={true}` prop) to avoid double-close.
 *   - OrderTimelineDrawer uses its own window listener independent of layerStack.
 *
 * Test coverage (5 quality dimensions per this repo's Playwright convention):
 *   1. SSOT      — nested overlays close in correct LIFO order; assertion
 *                  uses DOM selectors (toHaveCount, toBeVisible) not screenshots
 *   2. Perf      — no waitForTimeout; assertions use precise selectors
 *   3. Stale     — grep confirms the layerStack coordinator code is current
 *   4. Reuse     — reuses loginAsAdmin fixture and .canonical-modal-overlay
 *                  entry points from existing specs
 *   5. UX        — functional checks run in real page with mocked API responses
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockOrderModalEnv } from './fixtures/groupA_orderModal.js';
import { pickSideAndQty, submitUntilSent } from './fixtures/ticketEnv.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const readFile = (relPath) => readFileSync(path.resolve(__dirname, '..', relPath), 'utf-8');

// ─────────────────────────────────────────────────────────────────────────
// Static source checks — layerStack coordinator + registration status
// ─────────────────────────────────────────────────────────────────────────

test.describe('Static source checks — layerStack coordinator usage', () => {
  const layerStackSrc = readFile('src/lib/utils/layerStack.js');
  const symbolPanelSrc = readFile('src/lib/SymbolPanel.svelte');
  const selectSrc = readFile('src/lib/Select.svelte');

  test('layerStack module exports pushLayer and popLayer', () => {
    expect(layerStackSrc).toMatch(/export function pushLayer\(/);
    expect(layerStackSrc).toMatch(/export function popLayer\(/);
  });

  test('layerStack uses capture-phase stopPropagation for LIFO ordering', () => {
    expect(layerStackSrc).toMatch(/document\.addEventListener\('keydown',.*capture: true/);
    expect(layerStackSrc).toMatch(/event\.stopPropagation\(\);/);
  });

  test('SymbolPanel registers via pushLayer (Escape coordination)', () => {
    expect(symbolPanelSrc).toMatch(/import \{ pushLayer, popLayer \} from '\$lib\/utils\/layerStack\.js';/);
    expect(symbolPanelSrc).toMatch(/pushLayer\(onClose\)/);
  });

  test('Select component registers via pushLayer (dropdown Escape handling)', () => {
    expect(selectSrc).toMatch(/import \{ pushLayer, popLayer \} from '\$lib\/utils\/layerStack\.js';/);
    expect(selectSrc).toMatch(/pushLayer\(\(\) => \{ open = false; \}\);/);
  });

  test('OrderTicket accepts hostManagesEsc prop to skip its own Escape listener when embedded', () => {
    const orderTicketSrc = readFile('src/lib/order/OrderTicket.svelte');
    expect(orderTicketSrc).toMatch(/hostManagesEsc = false,/);
    expect(orderTicketSrc).toMatch(/When true, OrderTicket skips its own Escape keydown listener/);
  });

  test('SymbolPanel passes hostManagesEsc={true} to OrderTicket', () => {
    expect(symbolPanelSrc).toMatch(/hostManagesEsc=\{true\}/);
  });

  test('OrderTimelineDrawer uses its own window keydown listener (not layerStack)', () => {
    const drawerSrc = readFile('src/lib/order/OrderTimelineDrawer.svelte');
    expect(drawerSrc).toMatch(/window\.addEventListener\('keydown', onKeyDown\)/);
    // Confirm it does NOT use pushLayer
    expect(drawerSrc).not.toMatch(/pushLayer/);
  });
});

// ─────────────────────────────────────────────────────────────────────────
// Functional tests — real browser, dead API proxy (every /api call mocked)
// ─────────────────────────────────────────────────────────────────────────

/**
 * Opens SymbolPanel (with its embedded OrderTicket) from the Pulse header's
 * Order button. mockOrderModalEnv supplies the book, accounts, ticket depth,
 * preflight and the NFO instrument master the ticket needs to resolve NIFTY.
 */
async function openSymbolPanelFromPulse(page) {
  await mockOrderModalEnv(page);
  await loginAsAdmin(page);
  await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.ag-root-wrapper').first()).toBeVisible({ timeout: 20_000 });
  await page.locator('.pha-order').first().click();
  const symbolPanel = page.locator('.canonical-modal-overlay').first();
  await expect(symbolPanel, 'SymbolPanel modal must render').toBeVisible({ timeout: 8_000 });
  await expect(page.locator('.ot-modal').first(), 'embedded OrderTicket must render').toBeVisible({ timeout: 8_000 });
  return symbolPanel;
}

test.describe('Escape closes only the topmost layer, not an ancestor', () => {
  test.use({ viewport: { width: 1400, height: 900 } });
  test.setTimeout(90_000);

  test('Escape closes Select dropdown inside OrderTicket, leaves SymbolPanel open', async ({ page }) => {
    const symbolPanel = await openSymbolPanelFromPulse(page);

    // "Order type" Select is always rendered inside the ticket (OrderKnobsRow).
    await page.locator('#ot-type-sel').click();
    const selectDropdown = page.locator('.rbq-select-panel');
    await expect(selectDropdown, 'Select dropdown must open').toBeVisible({ timeout: 3_000 });

    await page.keyboard.press('Escape');
    await expect(selectDropdown, 'Select dropdown must close on Escape').toHaveCount(0, { timeout: 3_000 });
    await expect(symbolPanel, 'SymbolPanel must stay open when nested dropdown Escapes').toBeVisible({ timeout: 3_000 });
  });
});

test.describe('Clicking a nested overlay\'s backdrop closes only that layer', () => {
  test.use({ viewport: { width: 1400, height: 900 } });
  test.setTimeout(90_000);

  test('Clicking OrderTimelineDrawer backdrop closes drawer (standalone test)', async ({ page }) => {
    const row = {
      order_id: '999', tradingsymbol: 'INFY', exchange: 'NSE', transaction_type: 'BUY',
      quantity: 100, status: 'OPEN', order_timestamp: '2026-01-01 09:00:00', price: 1500,
      account: 'T1', variety: 'regular', product: 'CNC',
    };
    await page.route('**/api/charts/paper-status', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ enabled: true, open_order_count: 0, branch: 'main' }),
    }));
    await page.route('**/api/orders/**', (route) => {
      const url = route.request().url();
      const json = (body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
      if (route.request().method() !== 'GET') return json({ status: 'ok' });
      if (/\/orders\/999\/events(\?|$)/.test(url)) {
        return json([{ id: 1, order_id: 999, ts: '2026-01-01T09:00:00Z', kind: 'placed', message: 'Order placed', payload_json: null }]);
      }
      if (url.includes('/orders/events/recent')) return json([]);
      if (url.includes('/orders/algo/recent')) return json([]);
      if (url.includes('/orders/gtts')) return json({ gtts: [], count: 0 });
      if (/\/api\/orders\/?(\?.*)?$/.test(url)) return json({ rows: [row], refreshed_at: new Date().toISOString() });
      return route.continue();
    });

    await loginAsAdmin(page);
    await page.goto(`${BASE}/orders`, { waitUntil: 'domcontentloaded' });
    const card = page.locator('.order-card').filter({ hasText: /INFY/ }).first();
    await expect(card).toBeVisible({ timeout: 15_000 });
    await card.click();

    // OrderBook's per-order drawer (OrderTimelineDrawer) renders over the page.
    const drawer = page.locator('.otd-drawer');
    await expect(drawer, 'OrderTimelineDrawer must render').toBeVisible({ timeout: 5_000 });
    await expect(drawer.locator('.otd-symbol')).toHaveText(/INFY/);

    // Click the backdrop: the drawer closes.
    await page.locator('.otd-backdrop').click({ position: { x: 5, y: 5 } });
    await expect(drawer).toHaveCount(0, { timeout: 3_000 });
  });
});

// ─────────────────────────────────────────────────────────────────────────
// Functional tests — submit through stacked layers
// ─────────────────────────────────────────────────────────────────────────

test.describe('Submit button fires correctly through nested overlay layers', () => {
  test.use({ viewport: { width: 1400, height: 900 } });
  test.setTimeout(90_000);

  test('Submit button in OrderTicket nested in SymbolPanel fires correctly', async ({ page }) => {
    // Mock the ticket submit endpoint BEFORE the click so no real order leaves.
    let submitCallCount = 0;
    await page.route('**/api/orders/ticket**', (route) => {
      if (route.request().method() === 'POST') submitCallCount++;
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ orderId: 'mock-order-12345', status: 'PLACED', message: 'Order placed successfully' }) });
    });

    const symbolPanel = await openSymbolPanelFromPulse(page);
    await pickSideAndQty(page, 'BUY');

    const submitBtn = page.locator('.oes-common-submit').first();
    await expect(submitBtn, 'Submit must be enabled once side and qty are set').toBeEnabled({ timeout: 15_000 });
    await submitUntilSent(page, submitBtn);

    // The mocked endpoint was called. A single-leg accepted submit closes the host
    // SymbolPanel by design (the host's onSubmit closes it); only basket submits keep it
    // open across N calls. The panel must close cleanly, not stay stuck on a layer.
    await expect.poll(() => submitCallCount, { timeout: 10_000 }).toBeGreaterThan(0);
    await expect(symbolPanel, 'accepted single-leg submit closes the host SymbolPanel').toBeHidden({ timeout: 10_000 });
  });

  test('Submit button remains enabled and functional after user interaction', async ({ page }) => {
    await page.route('**/api/orders/margin-preview**', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ account: 'ZG0790', margin_available: 500000, margin_used: 0, estimate: { cash: 'NORMAL', margin: 'NORMAL' } }),
    }));

    const symbolPanel = await openSymbolPanelFromPulse(page);
    await pickSideAndQty(page, 'BUY');

    const submitBtn = page.locator('.oes-common-submit').first();
    await expect(submitBtn, 'Submit must be enabled once side and qty are set').toBeEnabled({ timeout: 15_000 });
    // Still enabled after an interaction pause: the modal stays fully functional while open.
    await page.locator('#ot-type-sel').click();
    await page.keyboard.press('Escape');
    await expect(submitBtn, 'Submit button must remain enabled while SymbolPanel is open').toBeEnabled();
    await expect(symbolPanel).toBeVisible();
  });
});
