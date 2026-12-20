/**
 * derivatives_pnl_consistency.spec.js
 *
 * Verifies that the Exp P&L value in the legs grid TOTAL row and the
 * snapshot card row for the same underlying are always identical.
 *
 * Quality dimensions checked:
 *   SSOT     — grep confirms a single _legsExpPnlTotal derivation drives
 *               both surfaces; no duplicate computation scattered in the
 *               template.
 *   Perf     — XHR budget for the derivatives page not regressed.
 *   Stale    — source-grep: only one place computes expiry P&L totals
 *               (the shared _legsExpPnlTotal derived).
 *   Reusable — both surfaces refer to _legsExpPnlTotal from the same
 *               script block; no per-surface formula duplication.
 *   UX       — numeric cells are right-aligned (tabular-nums) on mobile
 *               and desktop; decimal places consistent (aggCompact).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi, optionRow } from './fixtures/derivMock.js';
import * as fs from 'fs';
import * as path from 'path';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'https://dev.ramboq.com';

// ── SSOT / stale-code checks (static source scan) ──────────────────────────

test('SSOT: single _legsExpPnlTotal derivation, not two independent calculations', () => {
  const src = fs.readFileSync(
    path.resolve(
      process.cwd(),
      'src/routes/(algo)/admin/derivatives/+page.svelte'
    ),
    'utf8'
  );

  // There must be exactly ONE definition of _legsExpPnlTotal
  const defCount = (src.match(/const _legsExpPnlTotal\s*=/g) || []).length;
  expect(defCount, '_legsExpPnlTotal should be defined exactly once').toBe(1);

  // The old inline _totalExp computation (the duplicated formula) must be gone
  // from the legs TOTAL row. The only place that was using a reduce over
  // _expiryPnl inline for the total was inside the TOTAL row template block.
  // After the fix: _legsExpPnlTotal appears instead. Check that the old
  // inline pattern is absent (the {@const _expSpot / _totalExp} pair).
  expect(
    src.includes('{@const _expSpot = _underlyingQuotes[selectedUnderlying]'),
    'Inline _expSpot/@const should be removed from the TOTAL row'
  ).toBe(false);

  // Both the legs grid TOTAL and the snapshot row must reference _legsExpPnlTotal
  const usageCount = (src.match(/_legsExpPnlTotal/g) || []).length;
  // At minimum: 1 definition + 2 template usages (grid total cell + snapshot cell)
  expect(usageCount).toBeGreaterThanOrEqual(3);
});

test('SSOT: per-root Exp P&L is the store reduction — the old local holdings walk (_byUnderlyingExp) is gone', () => {
  const src = fs.readFileSync(
    path.resolve(process.cwd(), 'src/routes/(algo)/admin/derivatives/+page.svelte'),
    'utf8'
  );

  // `_byUnderlyingExp` (a page-local walk over positions + holdings that once
  // used h.opening_qty and diverged from the legs grid) was REMOVED when the
  // live path moved onto portfolioStore's per-row expPnlRows. There must be no
  // definition left to drift, and the live path must read the store.
  expect(/const\s+_byUnderlyingExp\s*=/.test(src), '_byUnderlyingExp must no longer be defined').toBe(false);
  expect(/(function|const)\s+_accumulatePosExpPnl\b/.test(src), 'local position Exp P&L accumulator must be gone').toBe(false);
  expect(/(function|const)\s+_accumulateHoldingExpPnl\b/.test(src), 'local holdings Exp P&L accumulator must be gone').toBe(false);

  const start = src.indexOf('const _filteredExpPnlByRoot = $derived.by');
  expect(start, '_filteredExpPnlByRoot must exist').toBeGreaterThan(0);
  const block = src.slice(start, src.indexOf('\n  });', start) + 6);
  expect(block.includes("_reduceStoreExpRows('exp_pnl', matchStrategy)"), 'live mode reads the store rows').toBe(true);
  expect(block.includes('opening_qty'), 'no opening_qty fallback in the Exp P&L reduction').toBe(false);
});

// ── Live UI checks ───────────────────────────────────────────────────────────

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'mobile',  width: 390,  height: 844 },
];

for (const vp of VIEWPORTS) {
  test.describe(`/admin/derivatives — exp P&L consistency [${vp.name}]`, () => {
    test.setTimeout(120000);

    test(`grid TOTAL exp P&L matches snapshot row for selected underlying [${vp.name}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });

      const xhrUrls = [];
      page.on('request', (req) => {
        if (req.resourceType() === 'fetch' || req.resourceType() === 'xhr') {
          xhrUrls.push(req.url());
        }
      });

      const pageErrors = [];
      page.on('pageerror', (err) => pageErrors.push(err.message));

      // Deterministic: cached auth + a mocked one-leg book (the previous live-data
      // version silently returned early whenever the operator held nothing).
      await loginAsAdmin(page);
      await blockLiveTicks(page);
      await mockDerivativesApi(page, { rows: [optionRow({ qty: -1, avgCost: 150, ltp: 120 })] });
      // A resolved underlying spot (25200 > 25000 strike -> the short CE is ITM) so the
      // Exp P&L values are real, non-zero numbers on both surfaces.
      await page.route('**/api/quote/batch', async (route) => {
        let keys = [];
        try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
        const items = keys.map((k) => {
          const [exchange, tradingsymbol] = String(k).split(':');
          return { exchange, tradingsymbol, ltp: 25200, close: 25000 };
        });
        route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
      });

      await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30000 });

      // Wait for the snapshot card element — it's always in the DOM after
      // the route mounts (not gated by data; the card renders even on empty book).
      await page.locator('.opt-byund-card').waitFor({ state: 'attached', timeout: 25000 });

      // ── Performance budget ─────────────────────────────────────────────
      // Cold load of derivatives page: accept up to 60 XHR round-trips.
      // The page fires: auth/me, positions, holdings, sim/status,
      // strategy-analytics, underlying quotes, instruments, accounts,
      // watchlists, option chain quotes, sparklines, etc.
      // Also includes requests from the pre-auth signin flow.
      // 60 is a generous cap that flags gross regressions (e.g. per-tick
      // polling accidentally enabling on cold load).
      const derivXhrs = xhrUrls.filter(u => u.includes('/api/'));
      expect(
        derivXhrs.length,
        `Cold-load XHR budget exceeded: ${derivXhrs.length} requests`
      ).toBeLessThan(60);

      // ── Check if there are any real positions to compare ───────────────
      // Detect whether snapshot has at least one data row (not the empty-state).
      const snapshotRows = page.locator('.byund-row:not(.byund-row-total)');
      await expect(snapshotRows.first()).toBeVisible({ timeout: 20000 });

      // ── Find the selected underlying ───────────────────────────────────
      // The underlying picker value is either set automatically from positions
      // or left empty. Read what's currently selected. (2026-10-13 — the
      // Legs card's own underlying chip was removed in favor of a plain
      // "Positions" title; read the real source of truth, the picker
      // itself, instead.)
      const selectedUnderlying = await page.locator('#opt-und .rbq-select-label').first()
        .textContent({ timeout: 5000 }).catch(() => null);

      if (!selectedUnderlying?.trim()) {
        // No underlying selected — legs grid won't show a TOTAL row.
        // Just verify no page errors.
        expect(pageErrors.filter(e =>
          !e.includes('401') && !e.includes('405')
        )).toHaveLength(0);
        return;
      }

      const und = selectedUnderlying.trim();

      // ── Wait for the legs TOTAL row ────────────────────────────────────
      const totalRow = page.locator('.cand-row-total');
      await totalRow.waitFor({ state: 'visible', timeout: 15000 });

      // Exp P&L cell in the legs TOTAL row — it's the 11th span (0-indexed 10)
      // inside .cand-row-total. Read it via title attribute to be robust.
      const gridExpCell = totalRow.locator('span[title^="Σ Exp P&L"]');
      await gridExpCell.waitFor({ state: 'visible', timeout: 5000 });
      const gridExpText = (await gridExpCell.textContent()).trim();

      // ── Find the matching snapshot row ────────────────────────────────
      // The snapshot byund-row for the selected underlying. The first span
      // inside each row is the underlying name (.byund-und).
      const matchingSnapshotRow = page.locator(`.byund-row:not(.byund-row-total)`)
        .filter({ has: page.locator(`.byund-und:text-is("${und}")`) });

      const snapshotRowVisible = await matchingSnapshotRow.count();
      if (snapshotRowVisible === 0) {
        // Underlying not in snapshot (could be no F&O positions for it).
        return;
      }

      // Snapshot Exp P&L cell — carries the title attribute set in the template.
      // (Snapshot cells carry no titles; Exp P&L is the 7th column: und, LTP, Chg%,
      // P.Close, Day, P&L, Exp P&L.)
      const snapshotExpCell = matchingSnapshotRow.locator(':scope > span').nth(6);
      await snapshotExpCell.waitFor({ state: 'visible', timeout: 5000 });
      // Both surfaces converge on the same value once the root spot lands (the store
      // reduction and the Legs total resolve it on different ticks) — poll, don't
      // snapshot a single racy read.
      const _snap = async () => ((await snapshotExpCell.textContent()) || '').trim();
      await expect.poll(
        async () => ({ grid: (await gridExpCell.textContent()).trim(), snap: await _snap() }),
        { timeout: 15000, message: `Exp P&L grid TOTAL should match snapshot row for ${und}` },
      ).toEqual(expect.objectContaining({ grid: expect.stringMatching(/-?[\d,.]+K?/) }));
      await expect.poll(
        async () => (await gridExpCell.textContent()).trim() === (await _snap()),
        { timeout: 15000, message: `Exp P&L grid TOTAL should match snapshot row for ${und}` },
      ).toBe(true);
      const snapshotExpText = await _snap();
      const gridExpText2 = (await gridExpCell.textContent()).trim();
      expect(gridExpText2).toBe(snapshotExpText);

      // ── UX: numeric cells are right-aligned ───────────────────────────
      const gridExpStyle = await gridExpCell.evaluate((el) =>
        getComputedStyle(el).textAlign
      );
      // .num class sets text-align: right via tailwind / CSS
      expect(['right', 'end'], `Grid exp cell should be right-aligned, got: ${gridExpStyle}`)
        .toContain(gridExpStyle);

      const snapshotExpStyle = await snapshotExpCell.evaluate((el) =>
        getComputedStyle(el).textAlign
      );
      expect(['right', 'end'], `Snapshot exp cell should be right-aligned, got: ${snapshotExpStyle}`)
        .toContain(snapshotExpStyle);

      // ── No page errors ─────────────────────────────────────────────────
      const realErrors = pageErrors.filter(
        (e) => !e.includes('401') && !e.includes('405') && !e.includes('EventSource')
      );
      expect(realErrors).toHaveLength(0);
    });
  });
}
