/**
 * The order action bar: cash / margin shown before Submit on every tab, with
 * clear states, and Submit always on screen (laptop and phone). All APIs mocked.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockChainEnv } from './fixtures/chainEnv.js';
import { mockOrderModalEnv } from './fixtures/groupA_orderModal.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { pickSideAndQty, TICKET_ACCT, TICKET_SYM } from './fixtures/ticketEnv.js';

const SIZES = [[1366, 768], [1700, 1000], [375, 812], [320, 640]];
const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

async function env(page, { diagnostics = { basket_margin_used: 152340, available_margin: 400000, margin_shortfall: 0 }, delayMs = 0, preflight = null, marketOpen = true } = {}) {
  await loginAsAdmin(page);
  await mockOrderModalEnv(page);
  await mockChainEnv(page);
  await mockMarketStatus(page, { nse_open: marketOpen, mcx_open: marketOpen });
  await page.route('**/api/funds**', (r) => r.fulfill(json({ rows: [{ account: TICKET_ACCT, cash: 250000, avail_margin: 400000, used_margin: 80000, collateral: 0 }] })));
  await page.route('**/api/orders/preflight*', async (r) => {
    if (preflight) return preflight(r);
    if (delayMs) await new Promise((res) => setTimeout(res, delayMs));
    return r.fulfill(json({ ok: true, blocked: [], diagnostics }));
  });
}

async function openTicket(page, prefill = {}) {
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => window.__stores?.openOrderTicketModal, null, { timeout: 45_000 });
  await page.evaluate((p) => window.__stores.openOrderTicketModal(p), prefill);
  const modal = page.locator('.oes-modal').first();
  await expect(modal).toBeVisible({ timeout: 15_000 });
  return modal;
}

/** Submit's whole box is inside the viewport and nothing covers its centre. */
async function expectSubmitOnScreen(page, scope) {
  const btn = scope.locator('.oes-common-submit').first();
  await expect(btn).toBeVisible();
  const r = await btn.evaluate((el) => {
    const b = el.getBoundingClientRect();
    const hit = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
    return { x: b.x, y: b.y, r: b.right, b: b.bottom, vw: innerWidth, vh: innerHeight, self: hit === el || el.contains(hit) };
  });
  expect(r.x).toBeGreaterThanOrEqual(0);
  expect(r.y).toBeGreaterThanOrEqual(0);
  expect(r.r).toBeLessThanOrEqual(r.vw);
  expect(r.b).toBeLessThanOrEqual(r.vh);
  expect(r.self, 'Submit is not covered').toBe(true);
}

/** No figure in the pill is cut off. */
async function expectFiguresWhole(scope) {
  const cut = await scope.locator('.oes-margin-pill-val').evaluateAll((els) => els.filter((e) => {
    const pill = e.closest('.oes-margin-pill').getBoundingClientRect();
    const b = e.getBoundingClientRect();
    return e.scrollWidth > e.clientWidth + 1 || b.right > pill.right + 1 || b.bottom > pill.bottom + 1;
  }).length);
  expect(cut).toBe(0);
}

test.describe('Order action bar @desktop-only', () => {
  test.setTimeout(120_000);

  for (const [w, h] of SIZES) {
    test(`ticket, chain leg and basket show the figure with Submit on screen at ${w}x${h}`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await env(page);
      const modal = await openTicket(page);
      const bar = modal.locator('.oes-common-actions');
      const submit = bar.locator('.oes-common-submit');

      // Cold: neutral (no buy / sell colour) and a sentence instead of a blank.
      await expect(bar.locator('.oes-cold-prompt')).toBeVisible();
      await expect(submit).toHaveClass(/oes-common-submit-neutral/);
      await expectSubmitOnScreen(page, modal);

      // Ticket.
      await pickSideAndQty(page, 'BUY');
      const pill = bar.locator('.oes-margin-pill');
      await expect(pill).toHaveAttribute('data-state', 'value', { timeout: 20_000 });
      await expect(pill).toContainText(w < 720 ? '1.52L' : '1,52,340');
      await expect(bar.getByTestId('submit-summary')).toContainText('BUY 1 lot');
      await expect(bar.getByTestId('submit-summary')).toContainText('@ ');
      await expectFiguresWhole(bar);
      await expectSubmitOnScreen(page, modal);

      // Chain: one leg, one account — the figure is there without pressing anything.
      await modal.getByRole('tab', { name: 'Chain', exact: true }).click();
      const add = modal.locator('.chain-grid-wrap button:has-text("+")');
      await add.first().click();
      await expect(pill).toHaveAttribute('data-state', 'value', { timeout: 20_000 });
      await expect(pill).toContainText(w < 720 ? '1.52L' : '1,52,340');
      await expect(bar.getByTestId('submit-summary')).toContainText('BUY 1 lot');
      await expectSubmitOnScreen(page, modal);

      // Four legs: the basket total, still pinned.
      for (let i = 1; i < 4; i++) await add.nth(i * 2).click({ force: true });
      await expect(bar.getByTestId('submit-summary')).toContainText('4 legs', { timeout: 10_000 });
      await expect(pill).toHaveAttribute('data-state', 'value', { timeout: 20_000 });
      await expectFiguresWhole(bar);
      await expectSubmitOnScreen(page, modal);

      // Ticket tab with legs staged: the bar still describes the basket Submit sends.
      await modal.getByRole('tab', { name: 'Ticket', exact: true }).click();
      await expect(bar.getByTestId('submit-summary')).toContainText('4 legs');
      await expectSubmitOnScreen(page, modal);
    });

    test(`/orders inline ticket keeps Submit on screen at ${w}x${h}`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await env(page);
      await page.goto(`/orders?symbol=${TICKET_SYM}&exchange=NFO`, { waitUntil: 'domcontentloaded' });
      const card = page.locator('.bucket-card-entry').first();
      await expect(card.locator('.oes-common-submit')).toBeVisible({ timeout: 45_000 });
      await pickSideAndQty(page, 'SELL');
      await expect(card.locator('.oes-margin-pill')).toHaveAttribute('data-state', 'value', { timeout: 20_000 });
      await expectSubmitOnScreen(page, card);
    });
  }

  test('computing then value; a changed quantity never shows the old figure', async ({ page }) => {
    let required = 1000;
    await env(page, { preflight: async (r) => {
      const n = required;
      await new Promise((res) => setTimeout(res, 900));
      return r.fulfill(json({ ok: true, blocked: [], diagnostics: { basket_margin_used: n, available_margin: 400000, margin_shortfall: 0 } }));
    } });
    const modal = await openTicket(page);
    await pickSideAndQty(page, 'BUY');
    const pill = modal.locator('.oes-margin-pill');
    await expect(pill).toContainText('1,000', { timeout: 20_000 });
    required = 2000;
    await modal.locator('.ot-lots-step').last().click();
    await expect(pill).toHaveAttribute('data-state', 'computing');
    await expect(pill).not.toContainText('1,000');
    await expect(pill).toContainText('2,000', { timeout: 20_000 });
  });

  test('short by X, shown together with the blocker message', async ({ page }) => {
    await env(page, { preflight: (r) => r.fulfill(json({
      ok: false, blocked: [{ code: 'MARGIN_SHORTFALL', reason: 'Margin short by 5000', fix: 'add funds' }],
      diagnostics: { basket_margin_used: 405000, available_margin: 400000, margin_shortfall: 5000 },
    })) });
    const modal = await openTicket(page);
    await pickSideAndQty(page, 'SELL');
    const pill = modal.locator('.oes-margin-pill');
    await expect(pill).toHaveAttribute('data-state', 'short', { timeout: 20_000 });
    await expect(pill).toContainText('Short');
    await expect(pill).toContainText('5,000');
    await expect(modal.locator('.oes-notice-err')).toContainText('Margin short by 5000');
  });

  for (const [name, preflight] of [
    ['a failed preview', (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"broker down"}' })],
    ['a preview with no figure', (r) => r.fulfill(json({ ok: true, blocked: [] }))],
  ]) {
    test(`${name} says unavailable on the ticket and the chain, never blank`, async ({ page }) => {
      await env(page, { preflight });
      const modal = await openTicket(page);
      await pickSideAndQty(page, 'BUY');
      const pill = modal.locator('.oes-margin-pill');
      await expect(pill).toHaveAttribute('data-state', 'unavailable', { timeout: 20_000 });
      await expect(pill).toContainText('Margin unavailable');
      await modal.getByRole('tab', { name: 'Chain', exact: true }).click();
      await modal.locator('.chain-grid-wrap button:has-text("+")').first().click();
      await expect(pill).toHaveAttribute('data-state', 'unavailable', { timeout: 20_000 });
    });
  }

  test('a closed market adds its warning and keeps the figure', async ({ page }) => {
    await env(page, { marketOpen: false });
    const modal = await openTicket(page);
    await pickSideAndQty(page, 'BUY');
    await expect(modal.locator('.oes-margin-pill')).toHaveAttribute('data-state', 'value', { timeout: 20_000 });
    await expect(modal.locator('.oes-notice-warn')).toContainText(/closed/i);
  });
});
