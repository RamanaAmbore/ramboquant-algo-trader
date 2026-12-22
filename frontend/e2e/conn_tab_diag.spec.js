/**
 * Diagnostic spec: "Conn tab does not have rows displayed"
 *
 * Checks three surfaces where the Conn tab appears:
 *   1. /activity page
 *   2. /orders Activity card
 *   3. ActivityLogModal (via navbar broker chip)
 *
 * For each surface captures:
 *   a. Screenshot
 *   b. .log-panel.log-rows .log-row count
 *   c. .log-panel.log-rows .log-debug count (empty-state sentinel)
 *   d. Inner text of first .log-row (truncated 200 chars)
 *   e. Network: did GET /api/admin/logs/conn fire? Status + size?
 *   f. Console errors/warnings
 *   g. document.querySelector('select.act-level-sel')?.value
 *   h. Did _t=Date.now() cache-buster appear in the request URL?
 *
 * Target: dev.ramboq.com ONLY (never prod).
 * Run:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *     npx playwright test e2e/conn_tab_diag.spec.js --project=chromium-desktop
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockOrderModalEnv } from './fixtures/groupA_orderModal.js';
import { mockBrokerHealthEnv, BROKER_ACCT } from './fixtures/brokerHealthMock.js';
import * as fs from 'fs';
import * as path from 'path';

const BASE = '';  // config baseURL (local server / mocked APIs)

// Ensure artifacts directory exists (spec-level, not relying on shell).
const ARTIFACTS_DIR = path.join(process.cwd(), 'artifacts');
if (!fs.existsSync(ARTIFACTS_DIR)) fs.mkdirSync(ARTIFACTS_DIR, { recursive: true });

/**
 * Capture all diagnostic fields for the Conn tab in the currently-visible surface.
 * Assumes the Conn tab is already active (aria-selected="true" or just clicked).
 * @param {import('@playwright/test').Page} page
 * @param {string} surfaceName - label used in console output
 * @param {string} screenshotPath - absolute path for the screenshot
 * @param {import('@playwright/test').Response[]} connResponses - network responses accumulated by caller
 */
async function captureDiagnostics(page, surfaceName, screenshotPath, connResponses) {
  // Wait up to 6s for either rows to appear OR an empty-state sentinel.
  // Avoids hard-coding a fixed wait; resolves as soon as DOM settles.
  await page.waitForFunction(() => {
    const rows   = document.querySelectorAll('.log-panel.log-rows .log-row');
    const debug  = document.querySelectorAll('.log-panel.log-rows .log-debug');
    return rows.length > 0 || debug.length > 0;
  }, { timeout: 6000 }).catch(() => { /* capture whatever is there */ });

  // Screenshot
  await page.screenshot({ path: screenshotPath, fullPage: false });

  // DOM counts
  const rowCount   = await page.evaluate(() =>
    document.querySelectorAll('.log-panel.log-rows .log-row').length);
  const debugCount = await page.evaluate(() =>
    document.querySelectorAll('.log-panel.log-rows .log-debug').length);

  // First row text
  const firstRowText = await page.evaluate(() => {
    const el = document.querySelector('.log-panel.log-rows .log-row');
    return el ? (el.textContent || el.innerHTML || '').trim().slice(0, 200) : '(none)';
  });

  // Level filter value
  const levelFilterValue = await page.evaluate(() =>
    document.querySelector('select.act-level-sel')?.value ?? '(not found)');

  // Network: latest conn response (set by caller before clicking tab)
  const latestConn = connResponses.length > 0 ? connResponses[connResponses.length - 1] : null;
  let connStatus   = '(no request fired)';
  let connSize     = '(n/a)';
  let connUrlFull  = '(n/a)';
  let hasCacheBuster = false;
  if (latestConn) {
    connStatus   = String(latestConn.status());
    connUrlFull  = latestConn.url();
    hasCacheBuster = /[?&]_t=\d+/.test(connUrlFull);
    try {
      const body = await latestConn.body();
      connSize = `${body.length} bytes`;
    } catch (_) {
      connSize = '(body unavailable)';
    }
  }

  console.log(`
========== ${surfaceName} ==========
Screenshot      : ${screenshotPath}
.log-row count  : ${rowCount}
.log-debug count: ${debugCount}
First row text  : ${firstRowText}
Level filter    : ${levelFilterValue}
/api/admin/logs/conn request fired? : ${latestConn ? 'YES' : 'NO'}
  Response status : ${connStatus}
  Response size   : ${connSize}
  URL (truncated) : ${connUrlFull.slice(0, 200)}
  Cache-buster (_t=...) present? : ${hasCacheBuster}
`);

  return {
    surfaceName, rowCount, debugCount, firstRowText,
    levelFilterValue, connFired: !!latestConn,
    connStatus, connSize, connUrlFull, hasCacheBuster,
  };
}

test.describe('Conn tab diagnostic — three surfaces', () => {
  test.describe.configure({ mode: 'serial' });
  test.use({ viewport: { width: 1400, height: 900 } });
  test.setTimeout(90_000);

  // ── Surface 1: /activity page ─────────────────────────────────────────
  test('surface 1 — /activity page Conn tab', async ({ page }) => {
    const consoleMessages = [];
    page.on('console', msg => {
      if (msg.type() === 'error' || msg.type() === 'warning') {
        consoleMessages.push(`[${msg.type().toUpperCase()}] ${msg.text()}`);
      }
    });
    page.on('pageerror', err => {
      consoleMessages.push(`[PAGEERROR] ${err.message}`);
    });

    await loginAsAdmin(page);
    await page.goto(`${BASE}/activity`, { waitUntil: 'domcontentloaded' });

    // Collect all /api/admin/logs/conn responses after navigation.
    const connResponses = [];
    page.on('response', r => {
      if (r.url().includes('/api/admin/logs/conn')) connResponses.push(r);
    });

    // Wait for network to settle (orders + agent initial polls).

    // Click the Conn tab.
    const connTab = page.locator('[role="tab"]:has-text("Conn")').first();
    await expect(connTab, 'Conn tab visible on /activity').toBeVisible({ timeout: 15_000 });
    await connTab.click();

    // Wait for the lazy conn poller to fire (deferred on first activation).
    // Either a /api/admin/logs/conn response arrives OR 4s elapses.
    await Promise.race([
      page.waitForResponse(r => r.url().includes('/api/admin/logs/conn'), { timeout: 6000 }),
      new Promise(res => setTimeout(res, 4000)),
    ]).catch(() => null);

    const result = await captureDiagnostics(
      page,
      'Surface 1: /activity page',
      path.join(ARTIFACTS_DIR, 'conn-tab-activity-page.png'),
      connResponses,
    );

    if (consoleMessages.length > 0) {
      console.log('Console messages on /activity:\n' + consoleMessages.join('\n'));
    }

    // Non-fatal assertions — report, don't fail hard, so the other surfaces run.
    // The test passes whether rows are present or absent; the diagnostics are the product.
    expect(typeof result.rowCount).toBe('number');
    expect(typeof result.levelFilterValue).toBe('string');
  });

  // ── Surface 2: /orders Activity card ─────────────────────────────────
  test('surface 2 — /orders Activity card is the OrderBook list (no Conn tab)', async ({ page }) => {
    const consoleMessages = [];
    page.on('pageerror', err => {
      consoleMessages.push(`[PAGEERROR] ${err.message}`);
    });
    await loginAsAdmin(page);
    await mockOrderModalEnv(page);
    await page.goto(`${BASE}/orders`, { waitUntil: 'domcontentloaded' });

    // The /orders card is the OrderBook list: the Conn tab lives on /activity
    // and in the ActivityLogModal, not on this card.
    const activityCard = page.locator('section.bucket-card-activity');
    await expect(activityCard, 'Activity card visible on /orders').toBeVisible({ timeout: 30_000 });
    await expect(activityCard.locator('[role="tab"]:has-text("Conn")'), 'no Conn tab on the /orders card').toHaveCount(0);
    await expect(activityCard.locator('.log-panel'), 'OrderBook card mounts no LogPanel').toHaveCount(0);
    await expect(activityCard.locator('[role="tablist"]'), 'OrderBook card has no tablist').toHaveCount(0);
    await expect(activityCard.locator('.lp-multicol'), 'OrderBook card never carries .lp-multicol').toHaveCount(0);

    if (consoleMessages.length > 0) {
      console.log('Console messages on /orders:\n' + consoleMessages.join('\n'));
    }
  });

  // ── Surface 3: broker chip → BrokerHealthBadge popover → Conn tab modal ──
  // The chip now toggles the BrokerHealthBadge popover (it no longer navigates);
  // the Conn tab opens from a right-click on that popover's account row.
  test('surface 3 — broker chip popover opens the Activity modal on the Conn tab', async ({ page }) => {
    const consoleMessages = [];
    page.on('pageerror', err => {
      consoleMessages.push(`[PAGEERROR] ${err.message}`);
    });
    await loginAsAdmin(page);
    await mockBrokerHealthEnv(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });

    const chip = page.locator('button.broker-chip').first();
    await expect(chip, 'broker chip visible').toBeVisible({ timeout: 30_000 });
    // broker-chip-partial carries a CSS pulse animation; force:true bypasses the stability check.
    await chip.click({ force: true });

    const brokerRow = page.locator('.ag-row').filter({ hasText: BROKER_ACCT }).first();
    await expect(brokerRow, 'broker popover shows the account row').toBeVisible({ timeout: 10_000 });
    await brokerRow.click({ button: 'right' });

    const overlay = page.locator('[role="dialog"][aria-label="Activity log"]');
    await expect(overlay, 'Activity modal opens from the account row').toBeVisible({ timeout: 8_000 });
    await expect(
      overlay.locator('[role="tab"][aria-selected="true"]:has-text("Conn")'),
      'Conn tab is selected on open',
    ).toBeVisible({ timeout: 5_000 });

    if (consoleMessages.length > 0) {
      console.log('Console messages (broker chip → modal):\n' + consoleMessages.join('\n'));
    }
  });
});
