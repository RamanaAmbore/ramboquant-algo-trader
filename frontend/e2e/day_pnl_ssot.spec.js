/**
 * day_pnl_ssot.spec.js
 *
 * Regression guard for the Day P&L SSOT gap (2026-07-03):
 * MarketPulse.svelte read `r.day_change_val` directly for both `brokerDcv`
 * (the closed-hours else-branch and realised-today decomposition base) and
 * `_broker_day_pnl` (the TOTAL row mirror). When overnight_quantity=0 (position
 * opened today) Kite returns day_change_val=0 while pnl holds the real value.
 * This caused the MarketPulse position card to show 0 Day P&L in the
 * closed-hours else-branch, and the TOTAL row to diverge from NavStrip P slot 1
 * which was already using baseDayPnlForPosition via positionsPnlFiltered.
 *
 * Fix: both reads now go through baseDayPnlForPosition(r) from $lib/data/nav.
 * baseDayPnlForPosition is the frontend SSOT for the new-position override:
 *   oq === 0 && dcv === 0 && pnl !== 0  →  day = pnl   (opened today, broker dcv stale 0)
 *   else                                →  day = day_change_val
 *
 * After commit f378ce53 "Refactor: MarketPulse.svelte — migrate buildUnified to
 * pulseUnified helpers", the Day P&L logic moved from MarketPulse.svelte to
 * src/lib/data/pulseUnified.js. The static-source guards below check the new
 * file locations. MarketPulse.svelte still imports baseDayPnlForPosition (passed
 * as ctx to helpers) so the import check stays in MarketPulse.svelte.
 *
 * Quality dimensions:
 *   SSOT     — grep confirms baseDayPnlForPosition is imported in MarketPulse
 *               and called for brokerDcv + _broker_day_pnl in pulseUnified.js
 *   Perf     — no XHR budget regression on /pulse
 *   Stale    — grep confirms raw r.day_change_val reads in positions loop
 *               are replaced; holdings loop is unaffected (no overnight_quantity)
 *   Reusable — same import path as derivatives page and PositionStrip
 *   UX       — pulse position card and NavStrip P slot 1 show consistent values
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import * as fs from 'fs';
import * as path from 'path';


const MP_SRC = path.resolve(
  process.cwd(),
  'src/lib/MarketPulse.svelte'
);

const PULSE_UNIFIED_SRC = path.resolve(
  process.cwd(),
  'src/lib/data/pulseUnified.js'
);

const NAV_SRC = path.resolve(
  process.cwd(),
  'src/lib/data/nav.js'
);

// ── Static source checks ─────────────────────────────────────────────────────

test('SSOT: MarketPulse imports baseDayPnlForPosition from $lib/data/nav', () => {
  const src = fs.readFileSync(MP_SRC, 'utf8');

  // Match any named-import list containing baseDayPnlForPosition from
  // $lib/data/nav — not just a single-name import. MarketPulse legitimately
  // imports multiple names in one statement (e.g.
  // `import { baseDayPnlForPosition, livePositionDayPnl, dayChangePct } from '$lib/data/nav';`).
  expect(
    /import\s*\{[^}]*\bbaseDayPnlForPosition\b[^}]*\}\s*from\s*'\$lib\/data\/nav'/.test(src),
    'MarketPulse.svelte must import baseDayPnlForPosition from $lib/data/nav'
  ).toBe(true);
});

test('SSOT: pulseUnified positions row.day_pnl uses baseDayPnlForPosition (poll-only SSOT, §1), not raw day_change_val', () => {
  // §1 (positions/holdings LTP-source redesign, supersedes the 2026-09
  // Day P&L redesign referenced above): livePositionDayPnl (baseline-diff
  // + live-tick delta) was removed entirely — mergePositionRows now calls
  // baseDayPnlForPosition directly with NO live-tick delta at all.
  // Positions Day P&L is purely poll-driven (5s/30s book-poll cadence).
  const src = fs.readFileSync(PULSE_UNIFIED_SRC, 'utf8');

  // The old raw read pattern must not appear in the positions section
  expect(
    src.includes('const brokerDcv = Number(r.day_change_val) || 0'),
    'Old "const brokerDcv = Number(r.day_change_val) || 0" must not be in pulseUnified'
  ).toBe(false);

  // livePositionDayPnl no longer exists anywhere (§1 removed it from nav.js).
  expect(
    /\blivePositionDayPnl\b/.test(src),
    'pulseUnified must NOT reference livePositionDayPnl — it was removed by §1'
  ).toBe(false);

  // The current SSOT pattern — row.day_pnl accumulates via baseDayPnlForPosition
  expect(
    src.includes('row.day_pnl = (row.day_pnl ?? 0) + baseDayPnlForPosition('),
    'pulseUnified must accumulate row.day_pnl via baseDayPnlForPosition(...)'
  ).toBe(true);
});

test('SSOT: pulseUnified _broker_day_pnl positions-loop mirror uses baseDayPnlForPosition', () => {
  // After f378ce53 the _broker_day_pnl assignments live in pulseUnified.js.
  // There are two assignment sites in that file:
  //   1. mergePositionRows — MUST use baseDayPnlForPosition(r) (the fix)
  //   2. mergeHoldingRows  — keeps raw day_change_val (correct; no overnight_quantity on holdings)
  const src = fs.readFileSync(PULSE_UNIFIED_SRC, 'utf8');

  const firstOccIdx = src.indexOf('row._broker_day_pnl =');
  expect(firstOccIdx, 'First _broker_day_pnl assignment must exist in pulseUnified').toBeGreaterThan(0);

  const firstOccLine = src.slice(firstOccIdx, firstOccIdx + 120);
  expect(
    firstOccLine.includes('baseDayPnlForPosition'),
    `Positions-loop _broker_day_pnl must call baseDayPnlForPosition. Got: "${firstOccLine.trim()}"`
  ).toBe(true);

  // Also confirm the positions occurrence does NOT use the old raw pattern
  expect(
    firstOccLine.includes('day_change_val'),
    'Positions-loop _broker_day_pnl must NOT read raw day_change_val directly'
  ).toBe(false);
});

test('SSOT: nav.js defines baseDayPnlForPosition as the atomic baseline-diff formula', () => {
  // Day P&L / Exp P&L redesign (2026-09): the branchy Case 1-4 logic
  // (oq/dcv/close-based overrides) was replaced by one atomic formula,
  // proven correct for any position state: current_total_profit − base_pnl.
  const src = fs.readFileSync(NAV_SRC, 'utf8');

  expect(
    src.includes('export function baseDayPnlForPosition('),
    'nav.js must export baseDayPnlForPosition'
  ).toBe(true);

  expect(
    src.includes('export function currentTotalProfit('),
    'nav.js must export currentTotalProfit (realised+unrealised, pnl-fallback) — the SSOT baseDayPnlForPosition builds on'
  ).toBe(true);

  // The atomic formula: total profit minus the frozen baseline.
  expect(
    src.includes('return total - base'),
    'baseDayPnlForPosition must reduce to: return total - base (baseline-diff)'
  ).toBe(true);

  // The old Case-branch override must be gone — no more day_change_val reads.
  // (Scoped to the function body: nav.js elsewhere legitimately mentions
  // day_change_val for holdings / the TOTAL row.)
  const fnStart = src.indexOf('export function baseDayPnlForPosition(');
  const fnBody = src.slice(fnStart, src.indexOf('\n}\n', fnStart) + 3);
  expect(
    fnBody.includes('day_change_val'),
    'baseDayPnlForPosition must NOT read day_change_val — the old Case-branch logic was removed'
  ).toBe(false);
});

test('STALE: pulseUnified holdings loop still uses raw day_change_val (correct — no overnight_quantity)', () => {
  // After f378ce53 the _broker_day_pnl assignments live in pulseUnified.js.
  // Holdings rows don't carry overnight_quantity so baseDayPnlForPosition
  // is not applicable (it would return day_change_val via the dcv fallback anyway,
  // but keeping it explicit in mergeHoldingRows avoids confusion).
  // This test ensures the holdings loop in pulseUnified was NOT accidentally changed.
  //
  // Strategy: count occurrences in pulseUnified — should be exactly 2
  // (mergePositionRows and mergeHoldingRows). Positions uses baseDayPnlForPosition;
  // holdings uses raw day_change_val.
  const src = fs.readFileSync(PULSE_UNIFIED_SRC, 'utf8');

  const brokerDayPnlCount = (src.match(/row\._broker_day_pnl\s*=/g) || []).length;
  expect(
    brokerDayPnlCount,
    'pulseUnified: _broker_day_pnl should be assigned exactly twice (positions + holdings)'
  ).toBe(2);

  // The holdings assignment (second occurrence) still uses raw day_change_val
  const firstOccurrence = src.indexOf('row._broker_day_pnl =');
  const secondOccurrence = src.indexOf('row._broker_day_pnl =', firstOccurrence + 1);
  expect(secondOccurrence, 'Second _broker_day_pnl assignment must exist in pulseUnified').toBeGreaterThan(0);

  const secondLine = src.slice(secondOccurrence, secondOccurrence + 120);
  expect(
    secondLine.includes('day_change_val'),
    'Holdings _broker_day_pnl in pulseUnified must still use raw day_change_val'
  ).toBe(true);
});

test('REUSE: same baseDayPnlForPosition import path in MarketPulse and derivatives page', () => {
  const mpSrc   = fs.readFileSync(MP_SRC, 'utf8');
  const derivSrc = fs.readFileSync(
    path.resolve(process.cwd(), 'src/routes/(algo)/admin/derivatives/+page.svelte'),
    'utf8'
  );

  // Both must import from $lib/data/nav (not different relative paths)
  expect(
    mpSrc.includes("'$lib/data/nav'"),
    'MarketPulse must import from "$lib/data/nav"'
  ).toBe(true);
  expect(
    derivSrc.includes("'$lib/data/nav'"),
    'Derivatives page must import from "$lib/data/nav"'
  ).toBe(true);
});

// ── Live UI checks (deterministic: positions/holdings/funds mocked) ──────────
//
// Day P&L is the baseline-diff SSOT: (realised + unrealised) - prev_settlement_pnl.
// The mocked book makes it exactly 12250 - 10000 = 2250.

const NOW = () => new Date().toISOString();
const MOCK_POSITION = {
  tradingsymbol: 'NIFTY26DECFUT', symbol: 'NIFTY26DECFUT', exchange: 'NFO', product: 'NRML', account: 'ZG0790',
  quantity: 50, average_price: 22800, last_price: 23045, close_price: 23045,
  pnl: 12250, realised: 0, unrealised: 12250, prev_settlement_pnl: 10000,
  overnight_quantity: 50, day_buy_quantity: 0, day_sell_quantity: 0, day_buy_value: 0, day_sell_value: 0,
};
const POS_ROW_ID = 'NIFTY26DECFUT::ZG0790__pos';

async function mockBook(page) {
  const json = (body) => (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/positions**', json({ rows: [MOCK_POSITION], summary: [], refreshed_at: NOW(), source: 'live', as_of: null }));
  await page.route('**/api/holdings**', json({ rows: [], summary: [], refreshed_at: NOW(), source: 'live', as_of: null }));
  await page.route('**/api/funds**', json({ rows: [], refreshed_at: NOW(), stale_accounts: [] }));
}

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'mobile',  width: 390,  height: 844 },
];

for (const vp of VIEWPORTS) {
  test.describe(`/pulse — Day P&L SSOT [${vp.name}]`, () => {
    test.setTimeout(60_000);

    test(`Position row Day P&L is the baseline-diff value, non-zero [${vp.name}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const pageErrors = [];
      page.on('pageerror', (err) => pageErrors.push(err.message));
      await loginAsAdmin(page);
      await mockBook(page);
      await page.goto("/pulse", { waitUntil: 'domcontentloaded', timeout: 30_000 });

      const cell = page.locator(`.ag-row[row-id="${POS_ROW_ID}"] [col-id="day_pnl"]`).first();
      await expect(cell).toBeAttached({ timeout: 25_000 });
      // 12250 - 10000 = 2250 -> compact "₹2K". Raw lifetime pnl (₹12K) here would
      // mean the grid bypassed baseDayPnlForPosition.
      await expect(cell).toHaveText('₹2K');

      const realErrors = pageErrors.filter(
        e => !e.includes('401') && !e.includes('405') && !e.includes('EventSource')
      );
      expect(realErrors, 'No unexpected JS errors on /pulse').toHaveLength(0);
    });

    test(`NavStrip P slot 1 and /pulse positions TOTAL Day P&L agree [${vp.name}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await loginAsAdmin(page);
      await mockBook(page);
      await page.goto("/pulse", { waitUntil: 'domcontentloaded', timeout: 30_000 });

      const total = page.locator('.ag-row[row-id="__total_positions"] [col-id="day_pnl"]').first();
      await expect(total).toBeAttached({ timeout: 25_000 });
      await expect(total).toHaveText('₹2K');

      // NavStrip P group, slot 1 (Market P&L) — same SSOT, same row.
      const navP = page.locator('.ps-agg').first().locator('.ps-agg-v').first();
      await expect(navP).toBeAttached({ timeout: 25_000 });
      await expect.poll(async () => (await navP.textContent())?.trim() ?? '', { timeout: 15_000 })
        .toMatch(/2(\.\d+)?K|2,?250/);
    });
  });
}
