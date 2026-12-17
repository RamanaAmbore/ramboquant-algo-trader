/**
 * Regression contract: LTP must NEVER regress to 0 once positive.
 *
 * Sleep audit Jun 2026 — definitive LTP-flicker fix. Extends the existing
 * `ltp_zero_guard.spec.js` (which sampled at 2s × 12 reads = 24s window
 * but selected the wrong column id `last_price` instead of the actual
 * `ltp` colId — so it was silently passing without sampling any cell).
 *
 * Strategy (Dec 2026 determinism rewrite):
 *   1. Pin the book, market and live stream: fixture positions/holdings, the
 *      batch quote endpoint echoing a positive LTP, market open, SSE aborted.
 *   2. Wait for the LTP cells to show a positive value (explicit condition).
 *   3. Record every LTP cell text transition in-page with a MutationObserver
 *      for a 60 s observation window. The observer sees each write the grid
 *      makes, so no per-read round trips are needed and no write is missed
 *      between samples.
 *   4. For every symbol whose first recorded value was positive, assert NO
 *      later value is 0 or a non-numeric placeholder.
 *
 * "Once a price is shown, it must stay shown until a real new value lands."
 *
 * Test dimensions covered:
 *   - SSOT: every visible LTP cell across the unified grid (both panels)
 *   - UX consistency: no flicker at any write during the observation window
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

const OBSERVATION_MS = 60_000;

/** Placeholder forms treated as "regressed": empty, dash, or zero. */
const isPlaceholder = (s) => {
  if (!s) return true;
  const compact = s.replace(/[\s,]/g, '');
  if (compact === '' || compact === '—' || compact === '-') return true;
  const n = Number(compact.replace(/[^\d.\-]/g, ''));
  return Number.isFinite(n) && n === 0;
};
const parsePositive = (s) => {
  const n = Number(s.replace(/[^\d.\-]/g, ''));
  return Number.isFinite(n) && n > 0 ? n : null;
};

test.describe('LTP no-flicker contract — never regress to zero', () => {
  test.describe.configure({ mode: 'serial' });
  test.setTimeout(180_000);

  test('positions + holdings + watchlist LTP cells stable over 60s', async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseEnv(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 60_000 });

    const ltpCells = page.locator('.ag-row [col-id="ltp"]');
    // Cold-start gate: the observation starts once a positive LTP is on screen.
    await expect.poll(async () => {
      const texts = await ltpCells.allTextContents();
      return texts.some((t) => parsePositive(t.trim()) != null);
    }, { timeout: 30_000 }).toBe(true);

    // Record every LTP cell write in-page for the observation window.
    await page.evaluate(() => {
      /** @type {Record<string, string[]>} */
      const history = {};
      window.__ltpHistory = history;
      const sample = (el) => {
        const row = el.closest('.ag-row');
        if (!row) return;
        // The grid splits a row into pinned-left and scrolling-right panes that
        // share one row-id; the LTP cell lives in the right pane.
        const sym = row.getAttribute('row-id') || '';
        const ltp = (el.textContent || '').trim();
        if (!sym) return;
        (history[sym] ??= []).push(ltp);
      };
      const snapshot = () => document.querySelectorAll('.ag-row [col-id="ltp"]').forEach(sample);
      snapshot();
      new MutationObserver((muts) => {
        for (const m of muts) {
          const target = m.target instanceof Element ? m.target : m.target.parentElement;
          const cell = target?.closest?.('[col-id="ltp"]');
          if (cell) sample(cell);
          for (const n of m.addedNodes) {
            if (n instanceof Element) n.querySelectorAll?.('[col-id="ltp"]').forEach(sample);
          }
        }
      }).observe(document.body, { subtree: true, childList: true, characterData: true });
    });

    // Observation window on the page clock (the observer runs in the page).
    await page.evaluate((ms) => new Promise((r) => setTimeout(r, ms)), OBSERVATION_MS);

    const cellHistory = await page.evaluate(() => window.__ltpHistory);

    /** @type {Array<{sym: string, samples: string[], firstZeroAt: number}>} */
    const regressions = [];
    for (const [sym, samples] of Object.entries(cellHistory)) {
      let sawPositive = false;
      for (let i = 0; i < samples.length; i++) {
        const v = parsePositive(samples[i]);
        if (v != null) sawPositive = true;
        else if (sawPositive && isPlaceholder(samples[i])) {
          regressions.push({ sym, samples, firstZeroAt: i });
          break;
        }
      }
    }

    const totalSymbols = Object.keys(cellHistory).length;
    console.log(`[ltp-no-flicker] observed ${totalSymbols} symbols over ${OBSERVATION_MS / 1000}s`);
    expect(totalSymbols, 'the observer must record at least one LTP cell').toBeGreaterThan(0);
    for (const r of regressions.slice(0, 10)) {
      const slice = r.samples.slice(Math.max(0, r.firstZeroAt - 2), r.firstZeroAt + 3);
      console.log(`  ${r.sym} @write[${r.firstZeroAt}] context: ${slice.join(' → ')}`);
    }
    expect(
      regressions.length,
      `${regressions.length} symbol(s) flickered to 0/"—" after showing a positive LTP over the observation window. ` +
        `First 3: ${regressions.slice(0, 3).map((r) => r.sym).join(', ')}`,
    ).toBe(0);
  });
});
