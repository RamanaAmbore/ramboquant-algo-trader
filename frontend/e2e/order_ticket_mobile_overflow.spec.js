/**
 * order_ticket_mobile_overflow.spec.js
 *
 * Operator: "order ticket window is wider than viewport mobile
 * sometimes". The modal's own width is capped (.ot-modal 96vw, .oes-modal
 * 100% of its wrapper) on mobile and both clip the X axis (overflow-x
 * hidden). This spec opens the real order ticket on /orders at a 360px
 * mobile viewport with a deterministic mocked environment (no live book,
 * no live instrument master) and asserts:
 *   1. the Submit control is visible and inside the viewport,
 *   2. no element inside the ticket overflows the viewport width,
 *   3. the document has no page-level horizontal scroll.
 *
 * Five quality dimensions:
 *   SSOT   — measures the rendered layout, not component state
 *   Perf   — one page load, no polling waits
 *   Stale  — no silent skips; every assertion always runs
 *   Reuse  — mockTicketEnv / openOrdersTicket from fixtures/ticketEnv.js
 *   UX     — the operator-visible controls (Submit, side pills) stay usable
 *
 * Run:
 *   cd frontend && npx playwright test e2e/order_ticket_mobile_overflow.spec.js
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { openOrdersTicket } from './fixtures/ticketEnv.js';
import { mockChainEnv, openOrdersChain } from './fixtures/chainEnv.js';

test.describe('order ticket: mobile overflow', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  test('order ticket at 360px: Submit visible, no overflow inside the ticket or the page', async ({ page }) => {
    test.setTimeout(120_000);
    const submit = await openOrdersTicket(page);

    // Submit must be a real, on-screen control at 360px.
    await expect(submit).toBeVisible({ timeout: 15_000 });
    const box = await submit.boundingBox();
    expect(box, 'Submit has a bounding box').not.toBeNull();
    const vw = await page.evaluate(() => window.innerWidth);
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(vw + 1);

    const report = await page.evaluate(() => {
      const w = window.innerWidth;
      const offenders = [];
      document.querySelectorAll('.oes-modal, .oes-modal *, .ot-modal, .ot-modal *').forEach((el) => {
        const r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) return;
        if (r.right > w + 2 || r.width > w + 2) {
          offenders.push({
            tag: el.tagName,
            cls: (el.className?.toString?.() || '').slice(0, 80),
            right: Math.round(r.right),
            width: Math.round(r.width),
          });
        }
      });
      return { docScrollWidth: document.documentElement.scrollWidth, vw: w, offenders };
    });

    expect(
      report.offenders,
      `elements overflowing the 360px viewport inside the order ticket: ${JSON.stringify(report.offenders)}`,
    ).toEqual([]);
    expect(
      report.docScrollWidth,
      `document scrollWidth (${report.docScrollWidth}) exceeds viewport (${report.vw})`,
    ).toBeLessThanOrEqual(report.vw + 2);
  });

  test('option chain + staged CE leg at 360px: Submit visible, no overflow inside the ticket or the page', async ({ page }) => {
    test.setTimeout(120_000);
    await mockChainEnv(page);
    await openOrdersChain(page);

    // Heaviest state: an ATM CE leg staged from the chain's own Buy control.
    await page.locator('.chain-btn-buy').first().click();
    const submit = page.locator('.oes-common-submit').first();
    await expect(submit).toBeVisible({ timeout: 15_000 });

    const report = await page.evaluate(() => {
      const w = window.innerWidth;
      const offenders = [];
      document.querySelectorAll('.oes-modal, .oes-modal *, .ot-modal, .ot-modal *').forEach((el) => {
        const r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) return;
        if (r.right > w + 2 || r.width > w + 2) {
          offenders.push({
            tag: el.tagName,
            cls: (el.className?.toString?.() || '').slice(0, 80),
            right: Math.round(r.right),
            width: Math.round(r.width),
          });
        }
      });
      return { docScrollWidth: document.documentElement.scrollWidth, vw: w, offenders };
    });

    expect(
      report.offenders,
      `elements overflowing the 360px viewport inside the chain ticket: ${JSON.stringify(report.offenders)}`,
    ).toEqual([]);
    expect(
      report.docScrollWidth,
      `document scrollWidth (${report.docScrollWidth}) exceeds viewport (${report.vw})`,
    ).toBeLessThanOrEqual(report.vw + 2);
  });
});
