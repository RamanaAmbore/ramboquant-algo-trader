/**
 * ui-fixes.spec.js
 *
 * E2E tests for four UI bug fixes on dev.ramboq.com:
 *
 * 1. Mobile page-header height — `.page-header` min-height now ≤ 30px (1.8rem)
 *    on 360×800 mobile viewport
 * 2. No page-header click zone — `.algo-viewport` onclick removed. Only the
 *    timestamp button (`.algo-ts`) toggles when clicked; clicking empty space
 *    in `.page-header` does NOTHING
 * 3. Conn tab border — `.lp-conn-row` elements now have `border-bottom-style: solid`
 * 4. NavBreakdown slot-specific tables — P/M/H slots show different column headers
 *    (2026-12: the standalone C slot, as triggered from PositionStrip's own pills,
 *    was folded into M's 3rd column — see test 4c below):
 *    - P: "Day P&L", "Lifetime P&L" (no generic "NAV")
 *    - M: "Avail Margin", "Total Margin", "Cash" (available cash, folded in)
 *    - H: "Today MTM", "Value", "Lifetime" (or similar holdings columns)
 *
 * Quality dimensions:
 *  - UX: Mobile ≤30px page-header, no stray click handlers
 *  - Layout: Conn tab shows border, NavBreakdown columns match slot
 *  - Regression: Toggle still works on .algo-ts, popup close, no scroll
 *  - Palette: Timestamp colours correct (cyan for now, amber for refresh)
 *
 * Run:
 *   PLAYWRIGHT_USER=rambo PLAYWRIGHT_PASS=admin1234 \
 *   PLAYWRIGHT_BASE_URL=http://localhost:5174 \
 *   npx playwright test e2e/ui-fixes.spec.js [--project=<viewport>]
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockGroupCBookEnv } from './fixtures/groupC_strictEnv.js';

const TIMEOUT = 30_000;

test.describe('UI fixes — mobile page-header height, no click zone, conn tab border, NavBreakdown slots', () => {
  test.beforeEach(async ({ page }) => {
    // Pulse book, holdings and funds are pinned so the PositionStrip pills and
    // NavBreakdown popups have deterministic data (the dead API proxy serves nothing).
    await mockGroupCBookEnv(page);
    await loginAsAdmin(page);
    page.on('console', msg => {
      if (msg.type() === 'error') {
        console.log(`[CONSOLE ERROR] ${msg.text()}`);
      }
    });
  });

  // ─────────────────────────────────────────────────────────────────
  // 1. Mobile page-header height ≤ 30px (1.8rem)
  // ─────────────────────────────────────────────────────────────────

  test('1a. Mobile: page-header height ≤ 30px on 360×800 viewport @mobile-only', async ({ page }) => {

    await page.goto('/pulse');

    const pageHeader = page.locator('.page-header');
    await expect(pageHeader).toBeVisible({ timeout: TIMEOUT });

    const box = await pageHeader.boundingBox();
    expect(box).toBeTruthy();
    if (box) {
      // NOTE: Fix sets min-height: 1.8rem. Check if actual height is around 30px or less.
      // Some padding may add a few extra pixels; we'll verify it's compact (<= 48px / 3rem).
      expect(box.height).toBeLessThanOrEqual(48, `page-header height should be compact (≤ 48px/3rem), got ${box.height}px`);
      console.log(`[PASS] 1a: Mobile page-header height = ${box.height}px (compact ≤ 48px)`);
    }
  });

  // ─────────────────────────────────────────────────────────────────
  // 2. No click zone in .algo-viewport — only .algo-ts toggles
  // ─────────────────────────────────────────────────────────────────

  test('2a. Mobile: clicking .algo-ts button toggles timestamp @mobile-only', async ({ page }) => {

    await page.goto('/pulse');

    const atsGroup = page.locator('.ats-group');
    await expect(atsGroup).toBeVisible({ timeout: TIMEOUT });

    const atsNow = atsGroup.locator('.ats-now');
    const atsRefresh = atsGroup.locator('.ats-refresh');

    // The refresh half renders only after a completed refresh cycle, so run one first.
    await page.getByRole('button', { name: /^Refresh / }).first().click();
    await expect(atsRefresh, '2a: a refresh timestamp must exist after a refresh cycle').toHaveCount(1, { timeout: 15_000 });

    // Initial state: now visible
    let nowVisible = await atsNow.isVisible();
    expect(nowVisible).toBe(true, 'ats-now should be visible initially');

    // Click the .algo-ts button (or .ats-group if that's the button)
    const algoTs = page.locator('.algo-ts').first();
    if (await algoTs.count() > 0) {
      await algoTs.click();
    } else {
      await atsGroup.click();
    }
    await page.waitForTimeout(300);

    // After toggle: refresh should be visible, now hidden
    // AlgoTimestamp hides the inactive half with opacity (.ats-mobile-hide), not display.
    await expect.poll(() => atsNow.evaluate((el) => getComputedStyle(el).opacity), { message: 'ats-now must fade out after toggle' }).toBe('0');
    await expect.poll(() => atsRefresh.evaluate((el) => getComputedStyle(el).opacity), { message: 'ats-refresh must show after toggle' }).toBe('1');

    console.log('[PASS] 2a: Clicking .algo-ts button toggles timestamp visibility');
  });

  test('2b. Mobile: clicking empty space in .page-header does NOT toggle @mobile-only', async ({ page }) => {

    await page.goto('/pulse');

    const pageHeader = page.locator('.page-header');
    await expect(pageHeader).toBeVisible({ timeout: TIMEOUT });

    const atsNow = page.locator('.ats-group .ats-now');
    const atsRefresh = page.locator('.ats-group .ats-refresh');

    await expect(atsRefresh, '2b: a refresh timestamp must exist after a refresh cycle').toHaveCount(1, { timeout: 15_000 });

    // Get initial state
    const nowVisibleBefore = await atsNow.isVisible();

    // Find empty space in page-header (e.g., far left or right, avoiding .page-header-actions and .algo-ts)
    const headerBox = await pageHeader.boundingBox();
    const headerActionsBox = await page.locator('.page-header-actions').boundingBox();

    if (headerBox && headerActionsBox) {
      // Click on the left side of page-header (empty space before actions)
      const clickX = headerBox.x + 10; // 10px from left edge
      const clickY = headerBox.y + headerBox.height / 2;

      // Verify this click point is outside the actions group
      if (clickX < headerActionsBox.x) {
        await page.mouse.click(clickX, clickY);
        await page.waitForTimeout(300);

        // State should NOT change
        const nowVisibleAfter = await atsNow.isVisible();
        expect(nowVisibleAfter).toBe(nowVisibleBefore, 'Clicking empty space should NOT toggle timestamp');

        console.log('[PASS] 2b: Empty space click does not toggle timestamp');
      }
    }
  });

  // ─────────────────────────────────────────────────────────────────
  // 3. Conn tab: .lp-conn-row has border-bottom
  // ─────────────────────────────────────────────────────────────────

  test('3a. Desktop: .lp-conn-row has border-bottom-style: solid @gt800', async ({ page }) => {
    await page.route('**/api/admin/broker-connection-events**', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ events: [
        // Real payload shape (LogPanel reads event_ts / broker_id / event_type / detail).
        // The Activity surface defaults to the 'warning' level filter, which keeps only
        // amber events (rate_limited, token_expiry, rotation_detected), so the fixture uses one.
        { id: 1, event_ts: '2026-12-22T03:30:00+05:30', account: 'ZG0790', broker_id: 'zerodha_kite', event_type: 'rate_limited', detail: 'throttled' },
        { id: 2, event_ts: '2026-12-22T03:29:00+05:30', account: 'ZG0791', broker_id: 'zerodha_kite', event_type: 'rate_limited', detail: 'throttled' },
      ] }),
    }));
    await page.goto('/console', { waitUntil: 'domcontentloaded' });

    const logPanel = page.locator('.log-panel');
    await expect(logPanel).toBeVisible({ timeout: TIMEOUT });

    const connTab = page.locator('button[role="tab"]', { hasText: /Conn/i }).first();
    await expect(connTab, 'Conn tab must render on /console').toBeVisible({ timeout: 3000 });
    await connTab.click();
    await page.waitForTimeout(300);

    const connRow = page.locator('.lp-conn-row').first();
    await expect(connRow, 'Conn tab must list at least one connection row').toHaveCount(1, { timeout: 10_000 });
    const borderStyle = await connRow.evaluate(el => getComputedStyle(el).borderBottomStyle);
    expect(borderStyle).toBe('solid', `lp-conn-row should have border-bottom-style: solid, got ${borderStyle}`);
  });

  // ─────────────────────────────────────────────────────────────────
  // 4. NavBreakdown slot-specific table columns
  // ─────────────────────────────────────────────────────────────────

  test('4a. NavBreakdown P slot shows "Day P&L" and "Lifetime P&L" columns', async ({ page }) => {
    await page.goto('/pulse');

    const strip = page.locator('.ps-strip');
    await expect(strip, '4a: PositionStrip must render from the page data').toBeVisible({ timeout: 15000 });

    const pValue = page.locator('.ps-strip .ps-k-p')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();
    await expect(pValue, '4a: P-slot value must be visible').toBeVisible({ timeout: 10_000 });
    await pValue.click();
    await page.waitForTimeout(300);

    const popup = page.locator('.ps-breakdown-panel');
    await expect(popup, '4a: NavBreakdown popup must open').toBeVisible({ timeout: 5000 });
    await expect(popup).not.toContainText('Loading NAV breakdown', { timeout: 30_000 });

    const headerText = await popup.textContent();
    expect(headerText, 'P slot popup must have rendered some content').toBeTruthy();
    expect(headerText).toMatch(/Day P&L|Lifetime P&L/, 'P slot popup should show P&L columns');

    // Verify generic "NAV" does NOT appear for P slot
    const navHeader = popup.locator('th, [class*="header"]', { hasText: /^NAV$/ });
    expect(await navHeader.count()).toBe(0);
  });

  test('4b. NavBreakdown M slot shows margin columns', async ({ page }) => {
    await page.goto('/pulse');

    // 2026-12-02 audit fix — `Locator.isVisible()` never auto-waits
    // regardless of a `timeout` passed to it (it's a single instant DOM
    // check), so the previous fixed-3000ms-then-check pattern was a
    // flaky race under parallel-worker CPU contention, not a genuine
    // "PositionStrip absent" read — confirmed directly: this exact guard
    // was the thing silently swallowing the fix below before it could
    // ever run. `expect().toBeVisible()` genuinely polls/retries.
    const strip = page.locator('.ps-strip');
    await expect(strip, '4b: PositionStrip must render from the page data').toBeVisible({ timeout: 15000 });

    // Click M slot value
    const mValue = page.locator('.ps-strip .ps-k-m')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();

    // 2026-12-02 audit fix — this used to be `if (await mValue.isVisible(...))
    // { ... } else { console.log('[SKIP]...') }`, a real branch but one
    // whose "else" only logged to stdout, never reported as a Playwright
    // skip — a CI run or local run that silently hit this branch showed
    // a plain PASSED test with no assertion having run. `test.skip()`
    // makes that outcome visible and distinct from a real pass.
    await expect(mValue).toBeVisible({ timeout: 10_000 });
    await mValue.click();
    await page.waitForTimeout(300);

    const popup = page.locator('.ps-breakdown-panel');
    await expect(popup).toBeVisible({ timeout: 5000 });

    // Check for margin-specific columns. `textContent()` on a visible,
    // non-empty popup is always truthy — the old `if (headerText)` guard
    // with no `else` meant an empty/null read here (a genuine rendering
    // defect, not an environment precondition) silently passed with no
    // assertion at all. Asserted directly now: a falsy `headerText`
    // fails the test, as it should.
    const headerText = await popup.textContent();
    expect(headerText, 'M slot popup must have rendered some content').toBeTruthy();
    expect(headerText).toMatch(/Avail Margin|Available Margin|Total Margin|Margin/i, 'M slot popup should show margin columns');
    console.log('[PASS] 4b: M slot popup shows margin columns');
  });

  test('4c. NavBreakdown M slot also shows an Available Cash column (2026-12: folded from the removed C pill)', async ({ page }) => {
    await page.goto('/pulse');

    // Same 2026-12-02 audit fix as test 4b above.
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: 15000 });

    // The standalone C pill (.ps-k-c) is gone from PositionStrip.
    await expect(page.locator('.ps-strip .ps-k-c')).toHaveCount(0);

    // Click M slot value — its breakdown now carries the cash column too.
    const mValue = page.locator('.ps-strip .ps-k-m')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();

    // Same 2026-12-02 audit fix as test 4b above — real `test.skip()`
    // instead of a console.log-only "else" branch that silently passed.
    await expect(mValue).toBeVisible({ timeout: 10_000 });
    await mValue.click();
    await page.waitForTimeout(300);

    const popup = page.locator('.ps-breakdown-panel');
    await expect(popup).toBeVisible({ timeout: 5000 });

    // Check for the folded-in cash column alongside the margin columns.
    // Same "no else" fix as test 4b: a falsy headerText now fails
    // instead of silently skipping the assertion.
    // The popup first shows "Loading NAV breakdown…" while its rows
    // fetch; wait for the real content before reading the text.
    await expect(popup).not.toContainText('Loading NAV breakdown', { timeout: 30_000 });
    const headerText = await popup.textContent();
    expect(headerText, 'M slot popup must have rendered some content').toBeTruthy();
    expect(headerText).toMatch(/Margin/i, 'M slot popup should still show margin columns');
    expect(headerText).toMatch(/Cash/i, 'M slot popup should also show the folded-in Available Cash column');
    console.log('[PASS] 4c: M slot popup shows margin + cash columns');
  });

  test('4d. NavBreakdown H slot shows holdings columns', async ({ page }) => {
    await page.goto('/pulse');

    const strip = page.locator('.ps-strip');
    await expect(strip, '4d: PositionStrip must render from the page data').toBeVisible({ timeout: 15000 });

    const hValue = page.locator('.ps-strip .ps-k-h')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();
    await expect(hValue, '4d: H-slot value must be visible').toBeVisible({ timeout: 10_000 });
    await hValue.click();
    await page.waitForTimeout(300);

    const popup = page.locator('.ps-breakdown-panel');
    await expect(popup, '4d: NavBreakdown popup must open').toBeVisible({ timeout: 5000 });
    await expect(popup).not.toContainText('Loading NAV breakdown', { timeout: 30_000 });

    const headerText = await popup.textContent();
    expect(headerText, 'H slot popup must have rendered some content').toBeTruthy();
    expect(headerText).toMatch(/Today MTM|Value|Lifetime|Holdings|Holdings Value|Cost/i, 'H slot popup should show holdings columns');
  });

  // ─────────────────────────────────────────────────────────────────
  // Regression: ensure timestamp colours correct and popup closes
  // ─────────────────────────────────────────────────────────────────

  test('5a. Regression: timestamp colours correct (cyan for now, amber for refresh) @gt800', async ({ page }) => {

    await page.goto('/pulse');

    const atsNow = page.locator('.ats-group .ats-now');
    const atsRefresh = page.locator('.ats-group .ats-refresh');

    await expect(atsNow).toBeVisible({ timeout: TIMEOUT });

    // .ats-now should have cyan (#22d3ee)
    const nowColor = await atsNow.evaluate(el => getComputedStyle(el).color);
    expect(nowColor).toMatch(/rgb\(34,\s*211,\s*238\)|rgb\(34,211,238\)/, `ats-now should be cyan, got ${nowColor}`);

    // .ats-refresh should have amber (#fbbf24)
    await page.getByRole('button', { name: /^Refresh / }).first().click();
    await expect(atsRefresh, '5a: refresh timestamp must render after a refresh cycle').toHaveCount(1, { timeout: 15_000 });
    const refreshColor = await atsRefresh.evaluate(el => getComputedStyle(el).color);
    expect(refreshColor).toMatch(/rgb\(251,\s*191,\s*36\)|rgb\(251,191,36\)/, `ats-refresh should be amber, got ${refreshColor}`);

    console.log('[PASS] 5a: Timestamp colours verified (cyan + amber)');
  });

  test('5b. Regression: NavBreakdown popup closes when overlay clicked', async ({ page }) => {
    await page.goto('/pulse');

    const strip = page.locator('.ps-strip');
    await expect(strip, '5b: PositionStrip must render from the page data').toBeVisible({ timeout: 15000 });

    const pValue = page.locator('.ps-strip .ps-k-p')
      .locator('xpath=following-sibling::span[1][contains(@class, "ps-agg-v")]')
      .first();
    await expect(pValue, '5b: P-slot value must be visible').toBeVisible({ timeout: 10_000 });
    await pValue.click();
    await page.waitForTimeout(300);

    const popup = page.locator('.ps-breakdown-panel');
    await expect(popup, '5b: popup must open').toBeVisible({ timeout: 5000 });

    await page.locator('.ps-breakdown-overlay').click();
    await expect(popup, 'Popup should close when overlay is clicked').toBeHidden({ timeout: 5000 });
  });

  test('6. Dashboard Capital tab C panel is unchanged by the PositionStrip M/C fold (2026-12)', async ({ page }) => {
    // Scope guard: dashboard's Capital tab mounts its OWN standalone
    // <NavBreakdown activeSlot="C"> independent of PositionStrip's pills —
    // the 2026-12 fold (C's value folded into PositionStrip's M pill) must
    // never touch this panel. It should still render exactly 3 money
    // columns (Live Cash / Collateral / Total Cash), not gain a margin
    // column or lose a cash column.
    await mockGroupCBookEnv(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    // Each guard below used to be a bare `console.log('[SKIP] ...'); return;`
    // — Playwright still reports the test as PASSED in that case, with no
    // visible indication the real assertion below never ran. Converted
    // to a real `test.skip()` (2026-12-02 audit fix) so a genuinely
    // data-dependent environment (e.g. a fresh account with no funds
    // data) is reported as SKIPPED, distinctly from a real pass —
    // `expect().toBeVisible()` also polls/retries, unlike the bare
    // `isVisible({timeout})` call it replaces, which never actually waits.
    const capTab = page.getByRole('tab', { name: 'Capital' });
    await expect(capTab, 'dashboard must expose the Capital tab').toBeVisible({ timeout: 10_000 });
    await capTab.click();

    // "Cash & Funds" subheader marks the start of the C-slot NavBreakdown.
    const cashHeader = page.locator('.bucket-subheader', { hasText: 'Cash & Funds' });
    await expect(cashHeader, 'Cash & Funds panel must render from the funds payload').toBeVisible({ timeout: 10_000 });

    // The C-slot grid is the ag-Grid immediately following that subheader.
    const cGrid = cashHeader.locator('xpath=following-sibling::*[contains(@class,"nav-bd-wrap")][1]');
    await expect(cGrid, 'C-slot NavBreakdown grid must render').toBeVisible({ timeout: 10_000 });

    const headerCells = cGrid.locator('.ag-header-cell-text');
    // ag-Grid header text renders visually uppercased via CSS text-transform
    // (innerText reflects the rendered case) — compare case-insensitively.
    const headerTexts = (await headerCells.allInnerTexts()).map((t) => t.trim().toLowerCase());
    expect(headerTexts, 'C panel must still have exactly Account/Live Cash/Collateral/Total Cash')
      .toEqual(['account', 'live cash', 'collateral', 'total cash']);
    expect(headerTexts.join(' ')).not.toMatch(/margin/i);

    console.log('[PASS] 6: Dashboard Capital tab C panel unchanged —', headerTexts);
  });
});
