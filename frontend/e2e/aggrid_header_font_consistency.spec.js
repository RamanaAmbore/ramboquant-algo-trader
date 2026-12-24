/**
 * aggrid_header_font_consistency.spec.js
 *
 * Asserts that every ag-Grid header on algo pages has:
 *   - A uniform computed font-size, equal to the shared SSOT token
 *     `--grid-header-font-size` (app.css, "Shared grid-header-look variables")
 *   - Numeric headers match string headers in font-size
 *   - Uniform header row height across all grids on a page
 *   - A monospace font-family
 *
 * The expected font-size is READ from the token, not hardcoded: the grid
 * header look was standardised onto one set of token values in fb9933b71
 * (0.65rem, weight 800, 0.06em, bg rgba(15,23,42,0.65)) to match the Legs
 * reference table. Card titles keep their own 0.6rem token, so the grid
 * header is intentionally NOT pairwise-equal to the Pulse bucket label (`.mp-bucket-label`, the title of each Pulse card); only
 * the monospace family is shared across the chrome families.
 *
 * Each algo route runs against mocked book + market data (dead API proxy in
 * the gate), so every route must render at least one grid — a page with no
 * grid is a failure, not a skip.
 *
 * Protected: .ag-theme-ramboq (public/cream) is NOT visited here.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

// Pages to check — each must be accessible after login.
// Routes that mount real ag-Grid tables (.ag-theme-algo). /orders,
// /admin/derivatives and /automation/activity render hand-rolled grids
// (no .ag-theme-algo in their markup), so they are out of scope for this
// ag-Grid header check; their header metrics are covered by their own specs.
const ALGO_ROUTES = [
  { path: '/dashboard',     label: 'dashboard' },
  { path: '/pulse',         label: 'pulse' },
  // History's only visible ag-Grid is the Tradebook tab (other tabs are
  // hand-rolled and the tradebook grid is display:none while empty).
  { path: '/admin/history', label: 'history', tab: 'Tradebook' },
];

const MONOSPACE_FAMILIES = ['monospace', 'Menlo', 'Consolas', 'SFMono', 'ui-monospace', 'Monaco', 'Courier'];
function isMonospaceStack(fontFamily) {
  if (!fontFamily) return false;
  return MONOSPACE_FAMILIES.some(f => fontFamily.toLowerCase().includes(f.toLowerCase()));
}

/**
 * Collect font-size + font-family + header-row height for every visible ag-Grid
 * on the current page.
 */
async function collectHeaderMetrics(page) {
  await page.waitForSelector('.ag-theme-algo .ag-header-cell-text', { timeout: 20_000 });

  return page.evaluate(() => {
    /** @type {{gridIndex:number,fontSizePx:number|null,numericFontSizePx:number|null,fontFamily:string|null,headerHeightPx:number|null}[]} */
    const results = [];
    const grids = document.querySelectorAll('.ag-theme-algo');
    grids.forEach((grid, i) => {
      const gridOffsetHeight = /** @type {HTMLElement} */ (grid).offsetHeight;
      if (gridOffsetHeight === 0) return; // hidden grid (display:none ancestor)

      const stringCell = grid.querySelector(
        '.ag-header-cell:not(.ag-numeric-header):not(.ag-right-aligned-header)'
      );
      const stringCellText = stringCell?.querySelector('.ag-header-cell-text') ?? null;
      const numericCell = grid.querySelector(
        '.ag-numeric-header .ag-header-cell-text, .ag-right-aligned-header .ag-header-cell-text'
      );
      // Leaf-column header row (last visible one) so column-group grids give a single-row height.
      const visibleHeaderRows = Array.from(grid.querySelectorAll('.ag-header-row'))
        .filter(r => /** @type {HTMLElement} */ (r).offsetHeight > 0);
      const lastHeaderRow = visibleHeaderRows.length > 0
        ? visibleHeaderRows[visibleHeaderRows.length - 1]
        : null;

      const cellStyle = stringCell ? getComputedStyle(stringCell) : null;
      const textStyle = stringCellText ? getComputedStyle(stringCellText) : null;
      const fontSizePx = textStyle
        ? parseFloat(textStyle.fontSize)
        : (cellStyle ? parseFloat(cellStyle.fontSize) : null);
      const fontFamily = cellStyle ? cellStyle.fontFamily : null;
      const numericFontSizePx = numericCell
        ? parseFloat(getComputedStyle(numericCell).fontSize)
        : null;
      const headerHeightPx = lastHeaderRow
        ? parseFloat(getComputedStyle(lastHeaderRow).height)
        : null;

      results.push({ gridIndex: i, fontSizePx, numericFontSizePx, fontFamily, headerHeightPx });
    });
    return results;
  });
}

/** SSOT grid-header font-size in px, read from app.css's token (rem × root font-size). */
async function gridHeaderTokenPx(page) {
  return page.evaluate(() => {
    const root = getComputedStyle(document.documentElement);
    const rem = parseFloat(root.fontSize);
    return parseFloat(root.getPropertyValue('--grid-header-font-size')) * rem;
  });
}

/** Mock book + market so each algo route renders its grids. */
async function mockAlgoGridEnv(page) {
  await mockPulseEnv(page);
  await mockDerivativesApi(page);
  // History: one tradebook fill so the Tradebook ag-Grid is visible (it is
  // display:none while it has no rows); other history tabs get empty sets.
  await page.route('**/api/admin/history/**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: [], total: 0, counts: {} }),
  }));
  await page.route('**/api/admin/history/tradebook**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: [{ trade_date: '2026-12-18', account: 'ZG0790', symbol: 'NIFTY26DEC25000CE', segment: 'NFO', side: 'BUY', quantity: 75, price: 150, trade_id: 'T1' }], total: 1 }),
  }));
}

// ── Per-route: uniform font-size, token match, monospace, uniform header height ──

for (const route of ALGO_ROUTES) {
  test(`${route.label} — all ag-Grid headers consistent font-size + height`, async ({ page }) => {
    await mockAlgoGridEnv(page);
    await loginAsAdmin(page);
    await page.goto(route.path, { waitUntil: 'domcontentloaded', timeout: 60_000 });
    if (route.tab) await page.getByText(route.tab, { exact: true }).first().click();

    const metrics = await collectHeaderMetrics(page);
    expect(metrics.length, `.ag-theme-algo grids rendered on ${route.path}`).toBeGreaterThan(0);

    const fontSizes = metrics.map(m => m.fontSizePx).filter((v) => v !== null);
    expect(fontSizes.length, `Expected font-size measurements on ${route.label}`).toBeGreaterThan(0);

    const canonicalSize = fontSizes[0];
    const tokenPx = await gridHeaderTokenPx(page);

    // 1. SSOT: every grid uses the same font-size
    for (const m of metrics) {
      if (m.fontSizePx !== null) {
        expect(m.fontSizePx,
          `Grid ${m.gridIndex} on ${route.label}: font-size ${m.fontSizePx}px ≠ canonical ${canonicalSize}px`
        ).toBeCloseTo(canonicalSize, 1);
      }
    }

    // 1b. SSOT (token): the shared --grid-header-font-size value
    expect(canonicalSize,
      `${route.label}: ag-Grid header font-size ${canonicalSize}px ≠ --grid-header-font-size ${tokenPx}px`
    ).toBeCloseTo(tokenPx, 1);

    // 1c. SSOT (font-family): every grid header resolves to a monospace stack
    for (const m of metrics) {
      if (m.fontFamily !== null) {
        expect(
          isMonospaceStack(m.fontFamily),
          `Grid ${m.gridIndex} on ${route.label}: fontFamily "${m.fontFamily}" — expected monospace stack`
        ).toBe(true);
      }
    }

    // 5. UX: numeric headers match string headers in font-size
    for (const m of metrics) {
      if (m.fontSizePx !== null && m.numericFontSizePx !== null) {
        expect(m.numericFontSizePx,
          `Grid ${m.gridIndex} on ${route.label}: numeric header font-size ${m.numericFontSizePx}px ≠ string header ${m.fontSizePx}px`
        ).toBeCloseTo(m.fontSizePx, 1);
      }
    }

    // Header height: all grids that have a header row share the same height
    const headerHeights = metrics.map(m => m.headerHeightPx).filter((v) => v !== null && v > 0);
    expect(headerHeights.length, `${route.label}: header rows measured`).toBeGreaterThan(0);
    const canonicalH = headerHeights[0];
    for (const h of headerHeights) {
      expect(h, `A grid on ${route.label} has header-height ${h}px ≠ canonical ${canonicalH}px`)
        .toBeCloseTo(canonicalH, 1);
    }
  });
}

// ── Cross-page consistency: every algo page reports the same header font-size ──

test('all algo pages share identical header font-size (cross-page SSOT)', async ({ page }) => {
  test.setTimeout(180_000);
  await mockAlgoGridEnv(page);
  await loginAsAdmin(page);
  const pageCanonicals = [];

  for (const route of ALGO_ROUTES) {
    await page.goto(route.path, { waitUntil: 'domcontentloaded', timeout: 60_000 });
    if (route.tab) await page.getByText(route.tab, { exact: true }).first().click();
    const metrics = await collectHeaderMetrics(page);
    const sizes = metrics.map(m => m.fontSizePx).filter((v) => v !== null);
    expect(sizes.length, `${route.label}: header font-size measured`).toBeGreaterThan(0);
    pageCanonicals.push({ route: route.label, size: sizes[0] });
  }

  const ref = pageCanonicals[0];
  for (const entry of pageCanonicals.slice(1)) {
    expect(entry.size,
      `${entry.route} header font-size ${entry.size}px ≠ ${ref.route} ${ref.size}px`
    ).toBeCloseTo(ref.size, 1);
  }
});

// ── Stale-code guard: no per-page style override for --ag-header-font-size ──

test('no inline --ag-header-font-size overrides on algo pages (stale guard)', async ({ page }) => {
  await mockAlgoGridEnv(page);
  await loginAsAdmin(page);
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.ag-theme-algo', { timeout: 20_000 });

  const overrides = await page.evaluate(() => {
    const hits = [];
    for (const sheet of Array.from(document.styleSheets)) {
      let rules;
      try { rules = Array.from(sheet.cssRules || []); } catch { continue; }
      for (const rule of rules) {
        if (rule.cssText && rule.cssText.includes('--ag-header-font-size')) {
          // Allowed: the canonical .ag-theme-algo and .ag-theme-ramboq definitions
          if (!rule.selectorText?.includes('ag-theme-algo') &&
              !rule.selectorText?.includes('ag-theme-ramboq')) {
            hits.push(rule.selectorText || '(unknown)');
          }
        }
      }
    }
    return hits;
  });

  expect(overrides,
    `Unexpected --ag-header-font-size overrides found: ${overrides.join(', ')}`
  ).toHaveLength(0);
});

// ── Cross-family: grid header ↔ card title ↔ tab share a monospace family ──
// On /pulse (MarketPulse: its card titles, AlgoTabs strip and ag-Grid together).
// Font-size is NOT pairwise-equal (grid header is the 0.65rem token; card
// titles keep their own 0.6rem token), so only the family and the grid
// header's background token are asserted here.

test('cross-family parity: ag-Grid header, card-title and tab share a monospace family', async ({ page }) => {
  await mockAlgoGridEnv(page);
  await loginAsAdmin(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 60_000 });

  await expect(page.locator('.ag-theme-algo .ag-header-cell').first()).toBeAttached({ timeout: 20_000 });
  await expect(page.locator('.mp-bucket-positions .ch-title').first()).toBeAttached({ timeout: 20_000 });
  await expect(page.locator('.algo-tab').first()).toBeAttached({ timeout: 20_000 });

  const families = await page.evaluate(() => {
    const collect = (el) => {
      if (!el) return null;
      const s = getComputedStyle(el);
      return { fontFamily: s.fontFamily };
    };
    return {
      gridCell:  collect(document.querySelector('.ag-theme-algo .ag-header-cell')),
      cardTitle: collect(document.querySelector('.mp-bucket-positions .ch-title')),
      tab:       collect(document.querySelector('.algo-tab')),
    };
  });

  for (const [label, data] of Object.entries(families)) {
    expect(isMonospaceStack(data?.fontFamily),
      `Cross-family parity: ${label} fontFamily "${data?.fontFamily}" — expected monospace stack`
    ).toBe(true);
  }

  // Background: the ag-header paints the shared grid-header tint (app.css
  // `--ag-header-background-color: var(--grid-header-bg)`) over an OPAQUE
  // floor, so rows scrolling underneath never show through. The computed
  // colour is therefore a solid rgb(), not the translucent token itself.
  const agHeaderBg = await page.evaluate(() =>
    getComputedStyle(document.querySelector('.ag-theme-algo .ag-header')).backgroundColor);
  expect(agHeaderBg, `ag-header background ${agHeaderBg} must be opaque (rows must not show through)`)
    .toMatch(/^rgb\(/);
});
