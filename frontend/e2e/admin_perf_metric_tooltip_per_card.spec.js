/**
 * admin_perf_metric_tooltip_per_card.spec.js
 *
 * Perf page headline stats (LOC, cc max, cc avg, LCP on FE cards;
 * LOC, cc max, cc avg, p95 on BE cards) converted to field-as-trigger
 * `hideButton` mode with per-card dynamic keying.
 *
 * The key concern: stats repeat per card in {#each feCards} / {#each beCards}
 * loops. State + anchor dicts are keyed dynamically by
 * `_perfHintKey('fe', card, 'loc')` etc. — ensuring every card instance
 * has independent popover state, not one shared across all cards.
 *
 * This spec verifies the keying actually works: opening card A's LOC tooltip
 * does NOT also open card B's LOC tooltip (would happen with a shared key or
 * missing keying logic).
 *
 * Run:
 *   npx playwright test e2e/admin_perf_metric_tooltip_per_card.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const PERF_URL = '/admin/metrics?tab=runtime';

test.describe('Admin Perf page — per-card metric tooltip independence', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    // Deterministic perf snapshot rows: the live dev DB's perf_snapshots may be
    // empty or lack hotspots, which would hide the very cards/table under test.
    const hs = [{ fn_name: 'heavyFn', cc: 31, line: 120 }, { fn_name: 'otherFn', cc: 18, line: 400 }];
    const mk = (side, name, loc) => ({
      side, page_or_route: name, loc, cc_max: 30, cc_avg: 4.2, lcp_ms: side === 'FE' ? 900 : null,
      route_p95_ms: side === 'BE' ? 120 : null, hotspots_json: hs, captured_at: '2026-12-15T00:00:00Z',
    });
    const rows = [
      mk('FE', '/pulse', 9000), mk('FE', '/dashboard', 8000), mk('FE', '/orders', 7000),
      mk('BE', '/api/positions', 3000), mk('BE', '/api/orders', 2500),
    ];
    await page.route('**/api/admin/perf/latest**', (r) => r.fulfill({ json: { rows } }));
    await page.route('**/api/admin/perf/regressions**', (r) => r.fulfill({ json: { regressions: [] } }));
    await page.route('**/api/admin/perf/history**', (r) => r.fulfill({ json: { rows: [] } }));
    await page.goto(PERF_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  });

  test('Per-card LOC tooltips are independent (card A LOC open ≠ card B LOC open)', async ({ page, viewport }) => {
    // Wait for at least two FE cards to render
    const feSection = page.locator('text=Frontend').first();
    await expect(feSection).toBeVisible({ timeout: 15_000 });

    const feCards = page.locator('.perf-card'); // Container for each FE card
    const cardCount = await feCards.count();
    if (cardCount < 2) {
      test.skip(true, 'Fewer than 2 FE cards rendered — cannot test per-card independence');
      return;
    }

    // Find LOC labels in the first two cards
    const firstCard = feCards.nth(0);
    const secondCard = feCards.nth(1);

    const firstLocLabel = firstCard.locator('.metric-label:has-text("LOC")').first();
    const secondLocLabel = secondCard.locator('.metric-label:has-text("LOC")').first();

    await expect(firstLocLabel).toBeVisible();
    await expect(secondLocLabel).toBeVisible();

    // OPEN card A's LOC tooltip
    await firstLocLabel.click();
    let popover = page.locator('[role="tooltip"]').first();
    await expect(popover).toBeVisible({ timeout: 2000 });

    // Verify it's actually open (contains tooltip content)
    const locHint = await popover.locator('.info-dt:has-text("WHAT")').count();
    expect(locHint).toBeGreaterThan(0);

    // Anchoring + independence, layout-agnostic (desktop = side-by-side cards; mobile =
    // stacked single column with a tall, viewport-clamped popover that can overlap
    // neighbouring labels, so "closer to A than B" is not a valid geometric test):
    //  - the popover must be adjacent to (within 40px of) the label that opened it;
    //  - ONLY the opened label's per-card state flips (aria-expanded), never the other's.
    const geom = async (loc) => loc.evaluate((el) => {
      const r = el.getBoundingClientRect();
      return { x: r.left, y: r.top, w: r.width, h: r.height };
    });
    const rectGap = (a, b) => {
      const dx = Math.max(a.x - (b.x + b.w), b.x - (a.x + a.w), 0);
      const dy = Math.max(a.y - (b.y + b.h), b.y - (a.y + a.h), 0);
      return Math.hypot(dx, dy);
    };
    expect(rectGap(await geom(firstLocLabel), await geom(popover))).toBeLessThan(40);
    await expect(firstLocLabel).toHaveAttribute('aria-expanded', 'true');
    await expect(secondLocLabel).toHaveAttribute('aria-expanded', 'false');

    // Close card A's tooltip
    await firstLocLabel.click();
    await expect(page.locator('[role="tooltip"]')).toHaveCount(0);

    // NOW open card B's LOC tooltip
    await secondLocLabel.click();
    popover = page.locator('[role="tooltip"]').first();
    await expect(popover).toBeVisible({ timeout: 2000 });

    // Card B's popover is adjacent to B's label, and only B's per-card state is open.
    expect(rectGap(await geom(secondLocLabel), await geom(popover))).toBeLessThan(40);
    await expect(secondLocLabel).toHaveAttribute('aria-expanded', 'true');
    await expect(firstLocLabel).toHaveAttribute('aria-expanded', 'false');
  });

  test('Different metrics on same card are independent (LOC ≠ cc max)', async ({ page }) => {
    // Verify that opening one metric's tooltip and then another on the same
    // card closes the first and shows only the second — per-metric independence.
    const feSection = page.locator('text=Frontend').first();
    await expect(feSection).toBeVisible({ timeout: 15_000 });

    const firstCard = page.locator('.perf-card').nth(0);
    const locLabel = firstCard.locator('.metric-label:has-text("LOC")').first();
    const ccMaxLabel = firstCard.locator('.metric-label:has-text("cc max")').first();

    await expect(locLabel).toBeVisible();
    await expect(ccMaxLabel).toBeVisible();

    // Open LOC
    await locLabel.click();
    let popover = page.locator('[role="tooltip"]').first();
    await expect(popover).toBeVisible({ timeout: 2000 });
    let text = (await popover.textContent()) || '';
    expect(text).toMatch(/LOC|lines of code/i);

    // Open cc max — should close LOC
    await ccMaxLabel.click();
    const tooltips = page.locator('[role="tooltip"]');
    await expect(tooltips).toHaveCount(1);
    text = (await tooltips.first().textContent()) || '';
    expect(text).toMatch(/cc|complexity/i);
  });

  test('Per-card tooltips show a hover PREVIEW (not a pin) and pin only on click (per-card state isolated)', async ({ page }) => {
    // 2026-10 hover-preview + click-to-pin reintroduction, modeled on
    // OptionsPayoff.svelte's own hover/pin tooltip: hovering a label
    // shows a transient preview that never pins and never claims the
    // app-wide singleton; only a click pins it.
    const feSection = page.locator('text=Frontend').first();
    await expect(feSection).toBeVisible({ timeout: 15_000 });

    const feCards = page.locator('.perf-card');
    const cardCount = await feCards.count();
    if (cardCount < 1) {
      test.skip(true, 'No FE cards rendered');
      return;
    }

    const firstCard = feCards.nth(0);
    const locLabel = firstCard.locator('.metric-label:has-text("LOC")').first();
    await expect(locLabel).toBeVisible();

    // HOVER shows a preview. A real `.hover()` proves the cursor
    // actually landed on the label.
    await locLabel.hover();
    await expect(page.locator('[role="tooltip"]')).toHaveCount(1);
    await expect(locLabel).toHaveAttribute('aria-expanded', 'false'); // preview only — not pinned

    // Moving away drops the preview — it never pinned.
    await page.mouse.move(5, 5);
    await expect(page.locator('[role="tooltip"]')).toHaveCount(0);

    // CLICK to pin open
    await locLabel.click();
    const popoverClick = page.locator('[role="tooltip"]').first();
    await expect(popoverClick).toBeVisible({ timeout: 2000 });
    await expect(popoverClick).toHaveAttribute('role', 'tooltip');
    await expect(locLabel).toHaveAttribute('aria-expanded', 'true');

    // Click to unpin
    await locLabel.click();
    await expect(page.locator('[role="tooltip"]')).toHaveCount(0);
  });

  test('Hotspot cc table header tooltip is also independent (single site, not looped)', async ({ page }) => {
    // The hotspot table header "cc" label is a single fixed site (not inside
    // an {#each} loop). Verify it also uses the hideButton+anchor pattern and works.
    // Rows are mocked with hotspots_json, so the section must render.
    const hotspotSection = page.locator('text=hotspot').first();
    await expect(hotspotSection).toBeVisible({ timeout: 15_000 });

    const ccHeader = page.locator('.perf-hotspot-table th.algo-table-num', { hasText: 'cc' }).first();
    const ccLabel = ccHeader.locator('.metric-label').first();

    await expect(ccLabel).toBeVisible();
    await expect(ccLabel).toHaveAttribute('role', 'button');
    await expect(ccLabel.locator('button.info-btn')).toHaveCount(0);

    // CLICK test
    await ccLabel.click();
    const popover = page.locator('[role="tooltip"]').first();
    await expect(popover).toBeVisible({ timeout: 2000 });
    await expect(popover).toContainText(/cc|complexity/);

    // Close
    await ccLabel.click();
    await expect(page.locator('[role="tooltip"]')).toHaveCount(0);
  });
});
