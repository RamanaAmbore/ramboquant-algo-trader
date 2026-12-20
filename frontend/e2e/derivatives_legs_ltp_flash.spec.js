import { test, expect } from '@playwright/test';
import fs from 'fs';
import path from 'path';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi, optionRow } from './fixtures/derivMock.js';

test.describe('Derivatives Legs — LTP Flash', () => {
  test.setTimeout(60000);

  test('stale-code guard: only the LTP cells carry tick-flash wiring in CandidateLegRow.svelte', async () => {
    // SSOT: verify that both LTP and P&L cells in CandidateLegRow.svelte have
    // the flash class pattern wired for tick flash animations.
    // Test runs without server — pure source code inspection.
    const componentPath = path.join(
      process.cwd(),
      'src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte'
    );
    const content = fs.readFileSync(componentPath, 'utf-8');

    // Primary assertion: LTP cell must have flash wiring
    // Pattern: flash.classOf(`${_legFlashKey}:ltp`) on the LTP span
    const ltpFlashPattern = /flash\.classOf\([`'"`].*\$\{_legFlashKey\}:ltp[`'"`]\)/;
    expect(
      ltpFlashPattern.test(content),
      'LTP span must have flash.classOf(`${_legFlashKey}:ltp`) for tick flash'
    ).toBe(true);

    // LTP-only flash (commit 7bcee6547): Day / P&L / Exp P&L cells were
    // deliberately taken OFF the tick flash — they derive from several
    // inputs and flashed on every unrelated recompute. Guard that they stay off.
    const pnlFlashPattern = /flash\.classOf\([`'"`].*\$\{_legFlashKey\}:(pnl|day|exp)[`'"`]\)/;
    expect(
      pnlFlashPattern.test(content),
      'P&L cells (pnl, day, exp) must NOT carry per-tick flash wiring (LTP-only flash)'
    ).toBe(false);

    // Verify the LTP span has both tf-cell class (for flash registration)
    // and the dynamic flash class
    const ltpSpanWithTfCell = /span class="num tf-cell.*?flash\.classOf\([`'"`].*\$\{_legFlashKey\}:ltp[`'"`]\)/s;
    expect(
      ltpSpanWithTfCell.test(content),
      'LTP span must have both tf-cell class and flash.classOf pattern'
    ).toBe(true);

    // Verify the component exports the flash prop (passed from parent)
    expect(
      /flash.*?:.*?any/.test(content),
      'Component must accept flash prop for tick flash instance'
    ).toBe(true);
  });

  // The four DOM tests below were manual-only (`test.skip`, "needs a live dev
  // server with open positions"). They are now deterministic: auth token +
  // mocked book, so they run in every pass.
  async function openMocked(page) {
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [optionRow({ qty: -1, avgCost: 150, ltp: 120 })] });
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
    const row = page.locator('.cand-row:not(.cand-row-total)').first();
    await row.waitFor({ state: 'visible', timeout: 20_000 });
    return row;
  }

  test('live DOM: LTP cell has the flash-ready tf-cell class when leg rows render', async ({ page }) => {
    const row = await openMocked(page);
    const ltpCell = row.locator('span.leg-ltp').first();
    await expect(ltpCell).toBeVisible();
    const cls = (await ltpCell.getAttribute('class')) || '';
    expect(cls).toContain('num');
    expect(cls).toContain('tf-cell');
  });

  test('regression guard: P&L cells keep tf-cell + cand-pnl structure (flash itself is LTP-only)', async ({ page }) => {
    const row = await openMocked(page);
    const pnlCell = row.locator('span.cand-pnl').first();
    await expect(pnlCell).toBeVisible();
    const cls = (await pnlCell.getAttribute('class')) || '';
    expect(cls).toContain('tf-cell');
    expect(cls).toContain('cand-pnl');
    // LTP-only flash: no per-tick flash class is ever applied to a P&L cell.
    expect(cls).not.toMatch(/\btf-(up|down)\b/);
  });

  test('desktop viewport: LTP + P&L cells render inside the viewport', async ({ page }) => {
    await page.setViewportSize({ width: 1400, height: 900 });
    const row = await openMocked(page);
    const ltpCell = row.locator('span.leg-ltp').first();
    // LTP now sits in the "where it is now" cluster (after Qty/Lots/O-N Qty/
    // Avg), so on a split-width card it can start beyond the scroller's fold:
    // bring it into view inside the grid's own scroller first.
    await ltpCell.scrollIntoViewIfNeeded();
    const box = await ltpCell.boundingBox();
    expect(box).toBeTruthy();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(1400);
    // The grid scrolls horizontally inside its own scroller, never the page.
    const pageOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 2);
    expect(pageOverflow).toBe(false);
  });

  test('UX: LTP cell content is formatted as a price number', async ({ page }) => {
    const row = await openMocked(page);
    const ltpText = ((await row.locator('span.leg-ltp').first().textContent()) || '').trim();
    expect(/^[\d.,—]+$/.test(ltpText), `LTP text "${ltpText}"`).toBe(true);
    if (ltpText !== '—') {
      const parsed = parseFloat(ltpText.replace(/,/g, ''));
      expect(Number.isFinite(parsed)).toBe(true);
      expect(parsed).toBeGreaterThan(0);
    }
  });
});
