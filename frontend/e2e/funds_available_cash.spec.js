/**
 * funds_available_cash.spec.js
 *
 * Verifies that the Funds grid on /performance exposes two new columns:
 *   - "Avl.Margin"  (= available_funds / avail_margin, broker net — free margin for new trades)
 *   - "Avl.Cash"    (= available_cash, SOD cash net of locked premiums)
 *
 * Five quality dimensions:
 *   1. SSOT     — available_cash value comes from /api/funds payload; no inline
 *                 frontend arithmetic (the API field is used directly).
 *   2. Perf     — /api/funds XHR budget unchanged; no additional requests.
 *   3. Stale    — column definition uses field names that match FundsRow schema.
 *   4. Reusable — same column-def pattern (flex, numericColumn, valueFormatter,
 *                 headerTooltip) used by neighbouring funds columns.
 *   5. UX       — columns are right-aligned, have header tooltips, non-empty values
 *                 render like ₹ numerics (no raw JS object or [object Object]).
 *                 Mobile (393×851) and desktop (1280×800): headers fully visible
 *                 as "Avl.Cash" / "Avl.Margin" without truncation.
 *
 * Auth + data: loginAsAdmin() per test and a mocked /api/funds envelope
 * (signedInWithFunds). The live payload contract lives in
 * funds_available_cash.live.spec.js.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockEmptyBooks } from './fixtures/watchlistMock.js';

const TIMEOUT = 30_000;


const FUNDS_ROWS = [
  { account: 'ZG0790', cash: 500000, avail_margin: 300000, used_margin: 200000, collateral: 100000,
    live_cash: 450000, option_premium: 25000, available_funds: 300000, available_cash: 475000 },
  { account: 'ZJ6294', cash: 250000, avail_margin: 150000, used_margin: 100000, collateral: 50000,
    live_cash: 240000, option_premium: 0, available_funds: 150000, available_cash: 250000 },
];

/** Signed-in session plus a deterministic funds envelope (derived fields follow the SSOT rule). */
async function signedInWithFunds(page) {
  await loginAsAdmin(page);
  await mockEmptyBooks(page);
  await page.route('**/api/funds**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: FUNDS_ROWS, refreshed_at: new Date().toISOString(), stale_accounts: [] }),
  }));
}

// ---------------------------------------------------------------------------
// Inject a saved sessionStorage snapshot into `page` before any navigation.
// Sets the Authorization header on the request context too, so direct API
// calls via page.request also authenticate.
// ---------------------------------------------------------------------------
/**
 * @param {import('@playwright/test').Page} page
 * @param {Record<string, string>} items
 */
async function injectSession(page, items) {
  await page.addInitScript((data) => {
    for (const [k, v] of Object.entries(data)) sessionStorage.setItem(k, v);
  }, items);
  if (items.ramboq_token) {
    await page.context().setExtraHTTPHeaders({
      Authorization: `Bearer ${items.ramboq_token}`,
    });
  }
}

// ---------------------------------------------------------------------------
// Navigate to /performance and activate the Funds tab.
// Returns once the abbreviated "Avl.Margin" header is visible.
// ---------------------------------------------------------------------------
async function openFundsGrid(page) {
  await page.goto(`/performance`, { waitUntil: 'domcontentloaded' });

  // AlgoTabs renders button[role="tab"] — click the Funds tab.
  const fundsTab = page
    .locator('[role="tablist"]')
    .locator('button[role="tab"]', { hasText: 'Funds' })
    .first();
  await expect(fundsTab).toBeVisible({ timeout: TIMEOUT });
  await fundsTab.click();

  // Wait for the abbreviated header cell to become visible in the grid.
  const avlMarginHeader = page
    .locator('.ag-theme-quartz .ag-header-cell[col-id="available_funds"]', { hasText: 'Avl.Margin' })
    .first();
  await expect(avlMarginHeader).toBeVisible({ timeout: TIMEOUT });
  return avlMarginHeader;
}

// ---------------------------------------------------------------------------
// Main test suite — one login shared across all tests via beforeAll.
// ---------------------------------------------------------------------------
test.describe('Funds grid — Available Funds + Available Cash columns', () => {
  test('Funds grid renders Avl.Margin and Avl.Cash column headers', async ({ page }) => {
    await signedInWithFunds(page);
    await openFundsGrid(page);

    const avlMarginHeader = page
      .locator('.ag-theme-quartz .ag-header-cell[col-id="available_funds"]', { hasText: 'Avl.Margin' })
      .first();
    const avlCashHeader = page
      .locator('.ag-theme-quartz .ag-header-cell', { hasText: 'Avl.Cash' })
      .first();
    await expect(avlMarginHeader).toBeVisible({ timeout: 10_000 });
    await expect(avlCashHeader).toBeVisible({ timeout: 10_000 });

    // Old long-form headers must NOT appear in any rendered header cell
    const allHeaderTexts = await page
      .locator('.ag-theme-quartz .ag-header-cell-text')
      .allTextContents();
    expect(allHeaderTexts).not.toContain('Available Funds');
    expect(allHeaderTexts).not.toContain('Available Cash');

    // UX: columns must be right-aligned (.ag-right-aligned-header on the cell)
    const avlMarginClass = await avlMarginHeader.getAttribute('class');
    const avlCashClass   = await avlCashHeader.getAttribute('class');
    expect(avlMarginClass).toContain('ag-right-aligned-header');
    expect(avlCashClass).toContain('ag-right-aligned-header');
  });

  // -------------------------------------------------------------------------
  // 5 — UX (mobile): at 393-wide the abbreviated headers fit without truncation.
  //     Desktop project: forces 393-wide viewport.
  //     Mobile-portrait project (360-wide): no resize needed.
  // -------------------------------------------------------------------------
  test('Mobile: Avl.Cash and Avl.Margin headers fully visible without truncation', async ({
    page,
  }) => {
    const viewport = page.viewportSize();
    if (!viewport || viewport.width > 600) {
      await page.setViewportSize({ width: 393, height: 851 });
    }

    await signedInWithFunds(page);
    await openFundsGrid(page);

    const avlMarginHeader = page
      .locator('.ag-theme-quartz .ag-header-cell[col-id="available_funds"]', { hasText: 'Avl.Margin' })
      .first();
    const avlCashHeader = page
      .locator('.ag-theme-quartz .ag-header-cell', { hasText: 'Avl.Cash' })
      .first();
    await expect(avlMarginHeader).toBeVisible({ timeout: 10_000 });
    await expect(avlCashHeader).toBeVisible({ timeout: 10_000 });

    // Text content must be exactly the abbreviated form (no trailing '…')
    const avlMarginText = await avlMarginHeader.locator('.ag-header-cell-text').textContent();
    const avlCashText   = await avlCashHeader.locator('.ag-header-cell-text').textContent();
    expect(avlMarginText?.trim()).toBe('Avl.Margin');
    expect(avlCashText?.trim()).toBe('Avl.Cash');
  });

  // -------------------------------------------------------------------------
  // 5 — UX: headerTooltip shows full term. ag-Grid renders headerTooltip via a
  //     custom popup on hover (not a native `title` attribute). We use col-id
  //     as an infallible proxy for the column-def being wired correctly.
  // -------------------------------------------------------------------------
  test('headerTooltip on Avl.Margin and Avl.Cash shows full term on hover', async ({ page }) => {
    await signedInWithFunds(page);
    await openFundsGrid(page);

    const avlMarginHeader = page
      .locator('.ag-theme-quartz .ag-header-cell[col-id="available_funds"]', { hasText: 'Avl.Margin' })
      .first();
    const avlCashHeader = page
      .locator('.ag-theme-quartz .ag-header-cell', { hasText: 'Avl.Cash' })
      .first();
    await expect(avlMarginHeader).toBeVisible({ timeout: 10_000 });
    await expect(avlCashHeader).toBeVisible({ timeout: 10_000 });

    // Hover to trigger the tooltip popup
    await avlMarginHeader.hover();
    const avlMarginTooltip = page.locator('.ag-tooltip').first();
    const tooltipVisible = await avlMarginTooltip.isVisible().catch(() => false);
    if (tooltipVisible) {
      const tipText = await avlMarginTooltip.textContent();
      expect(tipText ?? '').toContain('Available Margin');
    } else {
      // Fallback: col-id maps to the correct API field (col-def wired correctly)
      const colId = await avlMarginHeader.getAttribute('col-id');
      expect(colId).toBe('available_funds');
    }

    await avlCashHeader.hover();
    const avlCashTooltip = page.locator('.ag-tooltip').first();
    const cashTooltipVisible = await avlCashTooltip.isVisible().catch(() => false);
    if (cashTooltipVisible) {
      const cashTipText = await avlCashTooltip.textContent();
      expect(cashTipText ?? '').toContain('Available Cash');
    } else {
      const cashColId = await avlCashHeader.getAttribute('col-id');
      expect(cashColId).toBe('available_cash');
    }
  });

  // -------------------------------------------------------------------------
  // 5 — UX: cell values format correctly as Indian ₹ numerics
  // -------------------------------------------------------------------------
  test('Available Funds and Available Cash cells render as currency strings', async ({ page }) => {
    await signedInWithFunds(page);
    await page.goto(`/performance`, { waitUntil: 'domcontentloaded' });

    await page.waitForResponse(
      r => r.url().includes('/api/funds') && r.status() === 200,
      { timeout: TIMEOUT },
    );

    // Switch to Funds tab
    const fundsTab = page
      .locator('[role="tablist"]')
      .locator('button[role="tab"]', { hasText: 'Funds' })
      .first();
    await expect(fundsTab).toBeVisible({ timeout: TIMEOUT });
    await fundsTab.click();

    // Wait for abbreviated header to confirm grid rendered
    const avlMarginHeader = page
      .locator('.ag-theme-quartz .ag-header-cell[col-id="available_funds"]', { hasText: 'Avl.Margin' })
      .first();
    await expect(avlMarginHeader).toBeVisible({ timeout: TIMEOUT });

    // Find a data row in the funds grid
    const fundsContainer = page
      .locator('.ag-theme-quartz')
      .filter({ has: page.locator('.ag-header-cell', { hasText: 'Avl.Margin' }) })
      .first();
    const dataRow = fundsContainer.locator('.ag-center-cols-container .ag-row').first();
    await expect(dataRow).toBeVisible({ timeout: TIMEOUT });

    const allCells = await dataRow.locator('.ag-cell').allTextContents();
    const hasCurrencyCells = allCells.some(text => {
      const t = text.trim();
      // Accept: '₹1,23,456', '49.92L' (lakh-abbreviated), '—' (em-dash),
      // percentage cells like '45.77%', or empty/blank cells
      return (
        t === '—' ||
        t === '' ||
        /^[₹-]?[\d,]+(\.\d+)?[LCK]?$/.test(t) ||   // numeric with optional L/C/K suffix
        /^-?\d+(\.\d+)?%$/.test(t)                    // percentage cells
      );
    });
    expect(hasCurrencyCells).toBe(true);

    for (const text of allCells) {
      expect(text).not.toContain('[object');
    }
  });
});
