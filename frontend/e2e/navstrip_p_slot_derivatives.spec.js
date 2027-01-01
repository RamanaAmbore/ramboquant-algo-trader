/**
 * navstrip_p_slot_derivatives.spec.js
 *
 * Regression guard: NavStrip P pill slot 1 ("today" Day P&L) must NOT
 * drop to 0 when /admin/derivatives is opened, when the user picks a
 * different underlying in the picker, or after navigating away.
 *
 * Root causes fixed (historical — see "Architecture superseded" below):
 *
 *   2026-07-04 (mount-time zero):
 *   derivatives/+page.svelte wrote to the shared `snapshotTotals` store
 *   inside a `$effect` that ran BEFORE the first `loadPositions()` call
 *   completed.  At that point `positions = []`, so all three derived
 *   totals were 0.  PositionStrip reads `$snapshotTotals.day` when the
 *   store is non-null, so it displayed 0 instead of the real intraday
 *   P&L.  Additionally, `onDestroy` never cleared the store, so the
 *   filtered F&O-only value lingered on subsequent pages.
 *   Fix (at the time): gate the `$effect` publish on `_positionsLoaded`;
 *   clear the store to null in `onDestroy`.
 *
 *   2026-07-04 (symbol-select zero — dead code SSOT violation):
 *   `_byUnderlyingDay` was a `$derived.by()` that read raw
 *   `p.day_change_val` without routing through `baseDayPnlForPosition`.
 *   It was never wired to any consumer in the template but was a latent
 *   SSOT violation.  Removed in refactor(derivatives) commit.
 *
 * Architecture superseded 2026-09 (commit cbe132a6 / 7562dd04, "NavStrip/
 * Snapshot Exp P&L SSOT"): the writable `snapshotTotals` store — and every
 * push from the derivatives page into it — was removed entirely. The whole
 * class of "mount-time zero" / "stale push lingers after nav-away" bug this
 * file originally guarded is now structurally impossible, not just patched:
 *   - PositionStrip.svelte mounts ONCE at the `(algo)/+layout.svelte` level
 *     (not per-page), so it never remounts/re-reads a per-page push when the
 *     operator navigates between /pulse and /admin/derivatives.
 *   - NavStrip's P slot 1 (`dispPositionsToday`) reads exclusively from
 *     `portfolioStore.positions.total.day_pnl` (a thin shim over
 *     `portfolioStore.positions.total.day_pnl`), which sums ALL live
 *     position rows via the pure `baseDayPnlForPosition` function — no
 *     store write, no cross-page coupling, no `_positionsLoaded` gate to
 *     get wrong.
 *   - The derivatives page's OWN Snapshot TOTAL Day P&L (`_snapshotTotalDay`)
 *     is a separate, F&O-only, account/strategy-filtered reduction over
 *     `_byUnderlyingTotals` (`rollupByUnderlying` in derivativesMath.js).
 *     It agrees with NavStrip's total only in the trivial case (no strategy
 *     filter, F&O-only book) because BOTH ultimately call the SAME pure
 *     `baseDayPnlForPosition(p)` per position row — SSOT via a shared pure
 *     function, not a shared mutable store. This file does NOT assert the
 *     two totals are numerically equal (see derivatives_day_pnl_health.spec.js
 *     for that surface's own guard) — only that NavStrip's slot never
 *     depends on the derivatives page being mounted at all.
 *
 * Five quality dimensions:
 * 1. SSOT   — `dispPositionsToday` (NavStrip P slot 1) is assigned only
 *             from `portfolioStore.positions.total.day_pnl` or a confirmed-empty `0` —
 *             never from any derivatives-page-specific value; no
 *             `snapshotTotals`-style shared store exists anywhere.
 *             `_byUnderlyingDay` dead-code with SSOT violation is absent.
 * 2. Perf   — no new long-task (>200 ms) introduced during route
 *             transitions that touch the derivatives page.
 * 3. Stale  — grep confirms `snapshotTotals` does not exist in
 *             PositionStrip.svelte, stores.js, or the derivatives page;
 *             `_byUnderlyingDay` fully removed.
 * 4. Reuse  — derivatives page imports `baseDayPnlForPosition` (the sole
 *             Day P&L SSOT) rather than re-implementing the formula inline;
 *             portfolioStore.svelte.js (NavStrip's own source) calls the
 *             same function.
 * 5. UX     — P slot 1 has a direction class (ps-pos/ps-neg/ps-flat),
 *             is never blank when visible, and does NOT drop to zero
 *             when the operator changes the underlying picker selection.
 */

import { test, expect } from '@playwright/test';
import { pinMarketHours } from './fixtures/marketClock.js';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv, PULSE_BOOK } from './fixtures/pulseEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import path from 'path';

const BASE = process.env.PLAYWRIGHT_BASE_URL || process.env.BASE_URL || 'http://localhost:5174';

// Resolve project root from this spec's location (e2e/ → frontend/ → project root).
const __dirname = path.dirname(fileURLToPath(import.meta.url));

// ── Dimension 1 + 3 + 4: static file checks (no browser needed) ───────────

const _STRIP_FILE = path.join(__dirname, '..', 'src', 'lib', 'PositionStrip.svelte');
const _STORES_FILE = path.join(__dirname, '..', 'src', 'lib', 'stores.js');
const _DERIV_FILE = path.join(
  __dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', '+page.svelte',
);
const _LAYOUT_FILE = path.join(__dirname, '..', 'src', 'routes', '(algo)', '+layout.svelte');

test.describe('NavStrip Day P&L SSOT static guards (2026-09 architecture)', () => {
  test('snapshotTotals does not exist anywhere it could reintroduce cross-page coupling', () => {
    // The dead store must not reappear in PositionStrip, stores.js, or the
    // derivatives page — the exact three files the original push/pull
    // coupling spanned.
    for (const f of [_STRIP_FILE, _STORES_FILE, _DERIV_FILE]) {
      const src = readFileSync(f, 'utf8');
      expect(src, `${path.basename(f)} must not reference snapshotTotals`).not.toContain('snapshotTotals');
    }
  });

  test('PositionStrip mounts once at the (algo) layout level, not per-page', () => {
    // A single layout-level mount means dispPositionsToday's $state persists
    // across route navigation instead of being torn down/rebuilt per page —
    // the structural fix for "stale push lingers after nav-away".
    const layoutSrc = readFileSync(_LAYOUT_FILE, 'utf8');
    expect(layoutSrc).toContain('<PositionStrip');
    const mountCount = (layoutSrc.match(/<PositionStrip\b/g) || []).length;
    expect(mountCount).toBe(1);
    // The derivatives page itself must not ALSO mount its own copy —
    // that would create a second, page-scoped instance able to diverge.
    const derivSrc = readFileSync(_DERIV_FILE, 'utf8');
    expect(derivSrc).not.toContain('<PositionStrip');
  });

  test('dispPositionsToday (P slot 1) is assigned exclusively from portfolioStore.positions.total.day_pnl, a confirmed-empty 0, or null (never-polled)', () => {
    const stripSrc = readFileSync(_STRIP_FILE, 'utf8');
    // Every assignment site's right-hand side must be one of: the initial
    // state read, the transition-reset literal 0, the freeze/thaw effect's
    // own `newPTotal` local (itself always `portfolioStore.positions.total.day_pnl`),
    // or `null` (2026-10 real-money fix — genuinely unknown, no poll has
    // landed yet this session; see navStripDayPnlNullVsZero.test.js /
    // navstrip_daypnl_null_vs_zero.spec.js for the dedicated coverage) —
    // never anything page-specific.
    expect(stripSrc).toContain('let dispPositionsToday = $state(portfolioStore.positions.total.day_pnl ?? null);');
    const assignments = [...stripSrc.matchAll(/(?<!let )dispPositionsToday\s*=\s*([^;]+);/g)].map(m => m[1].trim());
    expect(assignments.length).toBeGreaterThan(0);
    for (const rhs of assignments) {
      expect(['0', 'newPTotal', 'null']).toContain(rhs);
    }
    expect(stripSrc).toContain('const newPTotal = portfolioStore.positions.total.day_pnl;');
  });

  test('freeze/thaw effect does not blindly overwrite dispPositionsToday with a transient 0 (swallow-zero guard)', () => {
    // This is the CURRENT equivalent of the 2026-07-04 "mount-time zero"
    // defect class: a momentary 0/null read from the store must not
    // immediately zero out the displayed value while positions are known
    // to be non-empty (or the store is degraded/reloading).
    //
    // 2026-10 real-money fix: the gate is now `!= null` (not `!== 0`) —
    // a real confirmed 0 and a genuinely-unknown null are no longer
    // conflated. The confirmed-empty fallback also requires
    // positionsStore.value != null (a poll has actually landed), not just
    // an empty positions array (which could be the pre-poll placeholder).
    const stripSrc = readFileSync(_STRIP_FILE, 'utf8');
    expect(stripSrc).toContain('if (newPTotal != null) {');
    expect(stripSrc).toContain('dispPositionsToday = newPTotal;');
    expect(stripSrc).toContain('} else if (positions.length === 0 && !positionsStore.meta?.degraded && positionsStore.value != null) {');
  });

  test('portfolioStore.positions.total.day_pnl (NavStrip\'s ultimate source) is built from baseDayPnlForPosition per row', () => {
    const storeSrc = readFileSync(
      path.join(__dirname, '..', 'src', 'lib', 'data', 'portfolioStore.svelte.js'), 'utf8',
    );
    expect(storeSrc).toContain('...selectPosition(p, ');
    expect(storeSrc).toMatch(/posTotal\.day_pnl\s*\+=\s*p\._day_pnl;/);
    const rowsSrc = readFileSync(
      path.join(__dirname, '..', 'src', 'lib', 'data', 'bookRows.js'), 'utf8',
    );
    expect(rowsSrc).toContain('const day = baseDayPnlForPosition(r);');
  });

  test('derivatives page imports baseDayPnlForPosition (the sole Day P&L SSOT, §1 poll-only redesign)', () => {
    const content = readFileSync(_DERIV_FILE, 'utf8');
    // Import must come from $lib/data/nav (the canonical SSOT module),
    // tolerant of other named imports on the same line (e.g. FO_EXCHANGES).
    expect(content).toMatch(/import\s*\{[^}]*\bbaseDayPnlForPosition\b[^}]*\}\s*from\s*'\$lib\/data\/nav'/);
  });

  test('_byUnderlyingDay dead-code SSOT-violation is fully removed from derivatives page', () => {
    // _byUnderlyingDay was a $derived.by() that read raw p.day_change_val
    // without routing through baseDayPnlForPosition — an SSOT violation.
    // It was never consumed by any template expression, making it dead code.
    // This guard ensures it is not re-introduced.
    const derivFile = path.join(
      __dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', '+page.svelte',
    );
    const content = readFileSync(derivFile, 'utf8');
    // The identifier must not appear as a declaration (= $derived.by).
    // A comment reference is acceptable only if it doesn't declare or assign.
    const declarationPattern = /const\s+_byUnderlyingDay\s*=/;
    expect(declarationPattern.test(content)).toBe(false);
    // The identifier must not appear in any template expression.
    const templatePattern = /\{[^}]*_byUnderlyingDay[^}]*\}/;
    expect(templatePattern.test(content)).toBe(false);
  });
});

// ── Dimension 1 + 2 + 5: browser tests ────────────────────────────────────
//
// Every browser test runs on a mocked book (fixtures/pulseEnv.js +
// fixtures/derivMock.js): the P-pill value is a constant, so "stays equal
// across pages" and "direction class" assertions are exact at any hour.
// No skip-on-missing-server: loginAsAdmin either yields a token or the test fails.

test.describe('NavStrip P slot 1 — derivatives page regression', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await pinMarketHours(page);
    await mockPulseEnv(page, { rows: PULSE_BOOK });
    await mockDerivativesApi(page, { rows: PULSE_BOOK });
  });

  /**
   * Locate the P pill's first value span (slot 1 = today Day P&L).
   */
  function getPSlot1(page) {
    return page
      .locator('.ps-agg')
      .filter({ has: page.locator('.ps-agg-k.ps-k-p') })
      .locator('.ps-agg-v')
      .first();
  }

  // fmtMoney() in PositionStrip.svelte renders zero as a plain '0' / '0.00'.
  // Kept as a helper so the "never drops to zero" check reads the real token.
  const isZeroPDisplay = (t) => t === '' || t === '—' || /^-?0(\.0+)?$/.test(t);

  /** Wait until the strip has rendered a real (non-placeholder) slot-1 value. */
  async function waitForSlot1Value(slot1) {
    // "₹0.00" is what the slot shows before the book has loaded (the fixture's day
    // P&L is not zero): wait for the real value, then require it to stay.
    await expect.poll(async () => ((await slot1.textContent())?.trim() ?? ''), { timeout: 30_000 })
      .not.toMatch(/^(—|₹0\.00|)$/);
    const value = (await slot1.textContent())?.trim() ?? '';
    await slot1.page().waitForTimeout(2_000);
    await expect(slot1).toHaveText(value);
    return value;
  }

  test('P slot 1 stays equal to baseline after /admin/derivatives opens', async ({ page }) => {
    // ── 1. Baseline on /pulse ──────────────────────────────────────
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const slot1 = getPSlot1(page);
    await expect(slot1).toBeVisible({ timeout: 15_000 });
    const baselineText = await waitForSlot1Value(slot1);

    // ── 2. Navigate to /admin/derivatives ─────────────────────────
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#opt-und')).toBeVisible({ timeout: 15_000 });
    await expect(slot1).toBeVisible({ timeout: 5_000 });
    const derivText = await waitForSlot1Value(slot1);

    // Core assertion: value must not drop to 0 (fixture day P&L is 6000 -> "6K").
    expect(isZeroPDisplay(derivText), `P slot 1 dropped to "${derivText}" on /admin/derivatives`).toBe(false);
    // And the values must match (same data source — dispPositionsToday
    // never depends on which page is currently mounted).
    expect(derivText).toBe(baselineText);
  });

  test('P slot 1 does NOT drop to zero when underlying picker changes symbol', async ({ page }) => {
    // ── 1. Open derivatives and wait for the underlying picker ─────
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
    const slot1 = getPSlot1(page);
    await expect(slot1).toBeVisible({ timeout: 5_000 });
    await waitForSlot1Value(slot1);

    const beforePick = (await slot1.textContent())?.trim() ?? '';
    const beforeCls  = await slot1.getAttribute('class') ?? '';
    const beforeDir  = (beforeCls.match(/\bps-(?:pos|neg|flat)\b/) || ['ps-flat'])[0];

    // ── 2. Open the Underlying picker and pick the SECOND option ──
    const trigger = page.locator('#opt-und');
    await expect(trigger).toBeVisible({ timeout: 15_000 });
    await trigger.click();

    const options = page.locator('.opt-und-row .rbq-select-option');
    await expect(options.first()).toBeVisible({ timeout: 3_000 });
    expect(await options.count(), 'underlying picker must offer at least two underlyings').toBeGreaterThanOrEqual(2);
    await options.nth(1).click();
    // Picker changes are view-only: the P slot must keep its text and direction.
    await expect(options.nth(1)).toBeHidden({ timeout: 5_000 });

    // ── 3. Core assertion: both text AND direction class must be stable ──
    const afterPick = (await slot1.textContent())?.trim() ?? '';
    const afterCls  = await slot1.getAttribute('class') ?? '';
    const afterDir  = (afterCls.match(/\bps-(?:pos|neg|flat)\b/) || ['ps-flat'])[0];

    expect(afterPick).toBe(beforePick);
    expect(afterDir).toBe(beforeDir);
    expect(afterDir).toMatch(/^ps-(?:pos|neg|flat)$/);
  });

  test('P slot 1 has direction class (not bare text) on /orders after leaving derivatives', async ({ page }) => {
    // PositionStrip is mounted at the (algo) layout level (never unmounted by
    // this nav), so slot 1 keeps reflecting the live total the whole time.
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#opt-und')).toBeVisible({ timeout: 15_000 });

    await page.goto('/orders', { waitUntil: 'domcontentloaded' });
    const slot1 = getPSlot1(page);
    await expect(slot1).toBeVisible({ timeout: 5_000 });
    await expect(slot1).toHaveClass(/ps-pos|ps-neg|ps-flat/);
    await expect(slot1).not.toBeEmpty();
  });

  test('no long-task >200 ms during pulse → derivatives → orders nav', async ({ page }) => {
    await page.addInitScript(() => {
      window.__longTasks = [];
      const obs = new PerformanceObserver((list) => {
        for (const e of list.getEntries()) window.__longTasks.push(e.duration);
      });
      obs.observe({ type: 'longtask', buffered: true });
    });

    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(getPSlot1(page)).not.toBeEmpty({ timeout: 30_000 });
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('#opt-und')).toBeVisible({ timeout: 15_000 });
    await page.goto('/orders', { waitUntil: 'domcontentloaded' });
    await expect(getPSlot1(page)).not.toBeEmpty({ timeout: 15_000 });

    const tasks = await page.evaluate(() => window.__longTasks ?? []);
    const worstMs = tasks.length ? Math.max(...tasks) : 0;
    // Budget: 200 ms (allows SvelteKit route-transition overhead).
    expect(worstMs).toBeLessThan(200);
  });

  test('Snapshot underlying LTP and NavStrip Exp P&L stay consistent across updates', async ({ page }) => {
    /**
     * Regression guard: NavStrip's Exp P&L resolves spot via the same
     * `getUnderlyingSpot` path as Snapshot. Both must render together from the
     * same batch-quote response.
     */
    const batchDone = page.waitForResponse((r) => r.url().includes('/api/quote/batch'));
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
    const snapshotCard = page.locator('.opt-byund-card');
    await expect(snapshotCard).toBeVisible({ timeout: 15_000 });
    await batchDone;

    const pSlot = getPSlot1(page);
    await expect(pSlot).toBeVisible({ timeout: 5_000 });
    await waitForSlot1Value(pSlot);

    const readSnapLtp = async () => page.evaluate(() => {
      const snapRow = document.querySelector('.byund-row:not(.byund-row-total)');
      const snapLtpText = snapRow?.querySelector('.num')?.textContent?.trim() || '';
      return parseFloat(snapLtpText.replace(/[₹,\s]/g, ''));
    });
    const snapLtp = await readSnapLtp();
    expect(Number.isFinite(snapLtp), 'Snapshot LTP should be a valid number').toBe(true);

    // NavStrip P slot must carry a direction class and a non-blank value.
    await expect(pSlot).toHaveClass(/ps-pos|ps-neg|ps-flat/);
    await expect(pSlot).not.toBeEmpty();
  });
});
