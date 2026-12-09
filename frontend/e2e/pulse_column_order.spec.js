/**
 * pulse_column_order.spec.js
 *
 * Verifies that the pinned/watchlist/movers (left grid, leftColDefs) and
 * the positions/holdings (right grid, rightColDefs) both show `Chg %`
 * BEFORE `Close` in the rendered column header sequence.
 *
 * Canonical cluster per CLAUDE.md:
 *   Symbol · 5d · LTP · Avg · Chg % · Close · Qty · Day P&L · P&L % · P&L
 *
 * Five quality dimensions (per feedback_test_dimensions.md):
 *   1. SSOT       — column header order in rendered DOM matches canonical
 *   2. Performance — cold-load unique API path count on /pulse ≤30
 *   3. Stale code  — old (wrong) header order (Close before Chg %) not in any grid
 *   4. Reusable    — every bucket grid Close header carries col-id="close" (single _prevCol source)
 *   5. UX          — cell-freshness-pulse animation still defined; LTP headers render
 *
 * Session is shared via beforeAll to stay under the 5-req/min login rate-limit.
 * Desktop only — mobile viewports collapse some grids and parallel mobile
 * projects trigger 429s from simultaneous login attempts.
 */

import { test, expect } from '@playwright/test';

// Restrict to desktop so narrow-viewport column virtualisation does not hide
// columns and so the auth rate-limit is not triggered by mobile siblings.
test.use({ viewport: { width: 1440, height: 900 } });

// Single login for the whole describe block.
test.describe.configure({ mode: 'serial' });

// Shared token injected once in beforeAll, reused by every test.
let sharedToken = null;

/**
 * Direct API login — avoids driving the /signin form 5× and saturating the
 * 5-req/min rate limit. Falls back to 'rambo' if 'ambore' is not present.
 */
async function acquireToken(request) {
  const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
  const PASS = process.env.PLAYWRIGHT_PASS   || 'admin1234';
  for (const user of ['ambore', 'rambo']) {
    const r = await request.post(`${BASE}/api/auth/login`, {
      data: { username: user, password: PASS },
    });
    if (r.ok()) {
      const body = await r.json();
      return body.access_token ?? null;
    }
  }
  return null;
}

test.describe('/pulse — column order: Chg % before Close', () => {

  // Skip entirely on mobile projects — the viewport skip guard inside each
  // test fires only after beforeAll, which would still attempt a login and
  // burn rate-limit tokens unnecessarily.
  test.skip(({ isMobile }) => isMobile, 'Desktop-only spec');

  test.beforeAll(async ({ request }) => {
    sharedToken = await acquireToken(request);
    if (!sharedToken) throw new Error('pulse_column_order: could not acquire auth token in beforeAll');
  });

  /** Navigate to /pulse with the shared token injected into sessionStorage. */
  async function gotoWithAuth(page) {
    const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
    await page.context().addInitScript((tok) => {
      sessionStorage.setItem('ramboq_token', tok);
    }, sharedToken);
    await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${sharedToken}` });
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });
  }

  // ── 1. SSOT: Chg % before Close in all bucket grids ─────────────────────────
  test('1. SSOT: all bucket grids show Chg % before Close', async ({ page }) => {
    test.setTimeout(90_000);
    const vp = page.viewportSize();
    if (vp && vp.width < 1000) { test.skip(); return; }

    await gotoWithAuth(page);
    await page.waitForSelector('.ag-theme-algo .ag-header-cell', { state: 'visible', timeout: 30_000 });
    await page.waitForTimeout(4000);

    const result = await page.evaluate(() => {
      function readGrid(grid) {
        const section   = grid.closest('.mp-bucket-wrap');
        const labelEl   = section?.querySelector('.mp-bucket-label');
        const label     = labelEl
          ? labelEl.textContent.trim()
          : (Array.from(section?.classList ?? []).find(c => c.startsWith('mp-bucket-') && c !== 'mp-bucket-wrap') ?? 'unknown').replace('mp-bucket-', '');

        const texts = Array.from(grid.querySelectorAll('.ag-header-cell'))
          .map(h => (h.querySelector('.ag-header-cell-text')?.textContent ?? '').trim())
          .filter(Boolean);

        return { label, texts, dayPctIdx: texts.findIndex(t => t === 'Chg %'), closeIdx: texts.indexOf('Close') };
      }
      return Array.from(document.querySelectorAll('.ag-theme-algo.bucket-grid')).map(readGrid);
    });

    console.log('--- Column header sequences ---');
    for (const g of result) {
      console.log(`  ${g.label}: [${g.texts.join(', ')}]`);
      console.log(`    Chg % @ ${g.dayPctIdx}, Close @ ${g.closeIdx}`);
    }

    expect(result.length, 'at least one grid must have rendered headers').toBeGreaterThan(0);

    let checkedCount = 0;
    for (const g of result) {
      if (g.dayPctIdx === -1 || g.closeIdx === -1) continue;
      checkedCount++;
      expect(g.dayPctIdx,
        `${g.label}: Chg % (${g.dayPctIdx}) must come BEFORE Close (${g.closeIdx})`
      ).toBeLessThan(g.closeIdx);
    }
    if (checkedCount === 0) {
      console.warn('WARN: no grid had both Chg % and Close — grid may be empty or positions/holdings unavailable.');
    }
  });

  // ── 2. Performance: cold-load unique API paths ≤30 ──────────────────────────
  test('2. Perf: cold-load unique /api path count ≤30', async ({ page }) => {
    test.setTimeout(90_000);
    const vp = page.viewportSize();
    if (vp && vp.width < 1000) { test.skip(); return; }

    const seenPaths = new Set();
    page.on('request', req => {
      if (!['fetch', 'xhr'].includes(req.resourceType())) return;
      try {
        const p = new URL(req.url()).pathname;
        if (p.startsWith('/api/')) seenPaths.add(p);
      } catch (_) { /* ignore */ }
    });

    await gotoWithAuth(page);
    await page.waitForTimeout(3000);

    const uniqueCount = seenPaths.size;
    console.log(`Unique /api paths: ${uniqueCount}`);
    console.log('Paths:', [...seenPaths].join(', '));
    expect(uniqueCount, `Unique /api path count ${uniqueCount} should be ≤30`).toBeLessThanOrEqual(30);
  });

  // ── 3. Stale: old wrong order (Close before Chg %) absent from all grids ─────
  test('3. Stale: no bucket grid renders Close before Chg %', async ({ page }) => {
    test.setTimeout(90_000);
    const vp = page.viewportSize();
    if (vp && vp.width < 1000) { test.skip(); return; }

    await gotoWithAuth(page);
    await page.waitForSelector('.ag-theme-algo .ag-header-cell', { state: 'visible', timeout: 30_000 });
    await page.waitForTimeout(4000);

    const wrongOrderBuckets = await page.evaluate(() => {
      function readGrid(grid) {
        const section   = grid.closest('.mp-bucket-wrap');
        const labelEl   = section?.querySelector('.mp-bucket-label');
        const label     = labelEl
          ? labelEl.textContent.trim()
          : (Array.from(section?.classList ?? []).find(c => c.startsWith('mp-bucket-') && c !== 'mp-bucket-wrap') ?? 'unknown').replace('mp-bucket-', '');
        const texts = Array.from(grid.querySelectorAll('.ag-header-cell'))
          .map(h => (h.querySelector('.ag-header-cell-text')?.textContent ?? '').trim())
          .filter(Boolean);
        return { label, texts, dayPctIdx: texts.findIndex(t => t === 'Chg %'), closeIdx: texts.indexOf('Close') };
      }
      return Array.from(document.querySelectorAll('.ag-theme-algo.bucket-grid'))
        .map(readGrid)
        .filter(g => g.dayPctIdx !== -1 && g.closeIdx !== -1 && g.closeIdx < g.dayPctIdx);
    });

    if (wrongOrderBuckets.length > 0) {
      console.log('Grids with wrong order (Close before Chg %):', JSON.stringify(wrongOrderBuckets, null, 2));
    }
    expect(wrongOrderBuckets.length,
      `${wrongOrderBuckets.length} grid(s) still show Close before Chg %: ${wrongOrderBuckets.map(g => g.label).join(', ')}`
    ).toBe(0);
  });

  // ── 4. Reusable: shared _prevCol — every Close header has col-id="close" ─────
  test('4. Reusable: every bucket grid Close header has col-id "close"', async ({ page }) => {
    test.setTimeout(90_000);
    const vp = page.viewportSize();
    if (vp && vp.width < 1000) { test.skip(); return; }

    await gotoWithAuth(page);
    await page.waitForSelector('.ag-theme-algo .ag-header-cell', { state: 'visible', timeout: 30_000 });
    await page.waitForTimeout(4000);

    const closeColIds = await page.evaluate(() => {
      const results = [];
      for (const grid of document.querySelectorAll('.ag-theme-algo.bucket-grid')) {
        const section = grid.closest('.mp-bucket-wrap');
        const labelEl = section?.querySelector('.mp-bucket-label');
        const label   = labelEl
          ? labelEl.textContent.trim()
          : (Array.from(section?.classList ?? []).find(c => c.startsWith('mp-bucket-') && c !== 'mp-bucket-wrap') ?? 'unknown').replace('mp-bucket-', '');
        for (const h of grid.querySelectorAll('.ag-header-cell')) {
          if ((h.querySelector('.ag-header-cell-text')?.textContent ?? '').trim() === 'Close') {
            results.push({ label, colId: h.getAttribute('col-id') });
            break;
          }
        }
      }
      return results;
    });

    console.log('Close col-id per grid:', JSON.stringify(closeColIds));
    expect(closeColIds.length, 'at least two grids must have a Close header').toBeGreaterThanOrEqual(2);
    for (const { label, colId } of closeColIds) {
      expect(colId, `${label}: Close header must have col-id="close"`).toBe('close');
    }
  });

  // ── 5. UX: freshness-shimmer class intact; LTP headers present ───────────────
  test('5. UX: LTP headers render; cell-freshness-pulse animation class defined', async ({ page }) => {
    test.setTimeout(90_000);
    const vp = page.viewportSize();
    if (vp && vp.width < 1000) { test.skip(); return; }

    await gotoWithAuth(page);
    await page.waitForSelector('.ag-theme-algo .ag-header-cell', { state: 'visible', timeout: 30_000 });
    await page.waitForTimeout(3000);

    // UX 1: LTP header appears in at least one grid.
    const ltpHeaderCount = await page.evaluate(() => {
      let count = 0;
      for (const grid of document.querySelectorAll('.ag-theme-algo.bucket-grid')) {
        if (Array.from(grid.querySelectorAll('.ag-header-cell'))
            .some(h => (h.querySelector('.ag-header-cell-text')?.textContent ?? '').trim() === 'LTP')) count++;
      }
      return count;
    });
    console.log('Grids with LTP header:', ltpHeaderCount);
    expect(ltpHeaderCount, 'LTP header must appear in at least one grid').toBeGreaterThan(0);

    // UX 2: cell-freshness-pulse CSS animation is still defined (freshness shimmer intact).
    const shimmerDefined = await page.evaluate(() => {
      const el = document.createElement('div');
      el.className = 'cell-freshness-pulse';
      el.style.cssText = 'position:absolute;top:-9999px;width:100px;height:20px;';
      document.body.appendChild(el);
      const anim = window.getComputedStyle(el, '::after').animationName;
      document.body.removeChild(el);
      return anim !== 'none' && anim !== '';
    });
    console.log('cell-freshness-pulse animation defined:', shimmerDefined);
    expect(shimmerDefined, 'cell-freshness-pulse ::after animation must be defined').toBe(true);

    // UX 3: in left-side grids, LTP appears BEFORE Chg % (canonical visual order).
    const ltpBeforeDayPct = await page.evaluate(() => {
      for (const cls of ['mp-bucket-pinwatch', 'mp-bucket-winners', 'mp-bucket-losers']) {
        const section = document.querySelector(`.${cls}`);
        if (!section) continue;
        const grid = section.querySelector('.ag-theme-algo.bucket-grid:not(.mp-grid-hidden)');
        if (!grid) continue;
        const texts = Array.from(grid.querySelectorAll('.ag-header-cell'))
          .map(h => (h.querySelector('.ag-header-cell-text')?.textContent ?? '').trim())
          .filter(Boolean);
        const ltpIdx = texts.indexOf('LTP'), dayPctIdx = texts.findIndex(t => t === 'Chg %');
        if (ltpIdx !== -1 && dayPctIdx !== -1) return { bucket: cls, ltpIdx, dayPctIdx };
      }
      return null;
    });
    if (ltpBeforeDayPct) {
      console.log(`Left grid (${ltpBeforeDayPct.bucket}): LTP@${ltpBeforeDayPct.ltpIdx} Chg %@${ltpBeforeDayPct.dayPctIdx}`);
      expect(ltpBeforeDayPct.ltpIdx, 'LTP must precede Chg %').toBeLessThan(ltpBeforeDayPct.dayPctIdx);
    }
  });

  // ── 6. UX: Positions grid — "Market P&L" header renders immediately
  //    after "Lots" (2026-12-09 reorder, operator: "Positions, I want to
  //    see the columns after lots column" — supersedes the 2026-12-03
  //    "Model immediately after Lots" placement; Model now follows the
  //    P&L cluster instead) ────────────────────────────────────────────
  test('6. UX: Positions grid header order has Market P&L immediately after Lots', async ({ page }) => {
    test.setTimeout(90_000);
    const vp = page.viewportSize();
    if (vp && vp.width < 1000) { test.skip(); return; }

    await gotoWithAuth(page);
    await page.waitForSelector('.ag-theme-algo .ag-header-cell', { state: 'visible', timeout: 30_000 });
    await page.waitForTimeout(4000);

    const result = await page.evaluate(() => {
      const section = document.querySelector('.mp-bucket-positions');
      const grid = section?.querySelector('.ag-theme-algo.bucket-grid');
      if (!grid) return null;
      const texts = Array.from(grid.querySelectorAll('.ag-header-cell'))
        .map(h => (h.querySelector('.ag-header-cell-text')?.textContent ?? '').trim())
        .filter(Boolean);
      return { texts, lotsIdx: texts.indexOf('Lots'), marketPnlIdx: texts.indexOf('Market P&L') };
    });

    if (!result) {
      console.warn('WARN: Positions grid not found — account may carry no positions.');
      return;
    }
    console.log(`Positions grid headers: [${result.texts.join(', ')}]`);
    if (result.lotsIdx === -1 || result.marketPnlIdx === -1) {
      console.warn('WARN: Lots or Market P&L header missing — grid may be empty.');
      return;
    }
    expect(result.marketPnlIdx, 'Market P&L header must immediately follow Lots').toBe(result.lotsIdx + 1);
  });

  // ── 7. Metric rename isolation: Positions "Market P&L" + "Model P&L",
  //    Holdings keeps its own "Day P&L" and has no Model P&L column ─────────
  test('7. Rename isolation: Positions shows Market P&L + Model P&L; Holdings keeps Day P&L', async ({ page }) => {
    test.setTimeout(90_000);
    const vp = page.viewportSize();
    if (vp && vp.width < 1000) { test.skip(); return; }

    await gotoWithAuth(page);
    await page.waitForSelector('.mp-bucket-positions .ag-theme-algo .ag-header-cell', { state: 'visible', timeout: 30_000 });
    await page.waitForSelector('.mp-bucket-holdings .ag-theme-algo .ag-header-cell', { state: 'visible', timeout: 30_000 });

    const headers = async (bucket) => page.evaluate((cls) => {
      const grid = document.querySelector(`.${cls} .ag-theme-algo.bucket-grid`);
      if (!grid) return null;
      return Array.from(grid.querySelectorAll('.ag-header-cell'))
        .map(h => (h.querySelector('.ag-header-cell-text')?.textContent ?? '').trim())
        .filter(Boolean);
    }, bucket);

    const positions = await headers('mp-bucket-positions');
    const holdings  = await headers('mp-bucket-holdings');
    console.log(`Positions headers: [${positions?.join(', ')}]`);
    console.log(`Holdings headers:  [${holdings?.join(', ')}]`);
    expect(positions, 'Positions grid must render').not.toBeNull();
    expect(holdings, 'Holdings grid must render').not.toBeNull();

    // 1. Positions day_pnl column is headed "Market P&L" (not the old "Day P&L").
    expect(positions, 'Positions must show "Market P&L"').toContain('Market P&L');
    expect(positions, 'Positions must not show the old "Day P&L" header').not.toContain('Day P&L');

    // 2. Holdings day_pnl column keeps its own "Day P&L" header, not "Market P&L".
    expect(holdings, 'Holdings must keep "Day P&L"').toContain('Day P&L');
    expect(holdings, 'Holdings must NOT be relabelled "Market P&L"').not.toContain('Market P&L');

    // 3. "Model P&L" exists on Positions only.
    expect(positions, 'Positions must show "Model P&L"').toContain('Model P&L');
    expect(holdings, 'Holdings must NOT show "Model P&L"').not.toContain('Model P&L');
  });

});
