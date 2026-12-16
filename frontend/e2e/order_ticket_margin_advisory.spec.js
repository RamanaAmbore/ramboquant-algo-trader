/**
 * order_ticket_margin_advisory.spec.js — false "Required margin ... exceeds
 * available" fix (2026-12-16, GOLDM short add on ZG0790: required 262,856 vs
 * equity-wallet net 141,002, yet the broker accepted the order).
 *
 * Every network call is mocked. The real shipped notice builder
 * (order/modalNotice.js) is loaded into the page through the dev server and
 * the exact preflight payload shapes the backend now emits are fed through it;
 * the resulting notice is rendered into the page and asserted on the DOM.
 */
import { test, expect } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/', { waitUntil: 'domcontentloaded' });
});

async function render(page, margin) {
  await page.evaluate(async (margin) => {
    const m = await import('/src/lib/order/modalNotice.js');
    const n = m.buildModalNotice({ margin, mktExch: 'MCX', mktOpen: true, draft: false, mode: 'live' });
    document.getElementById('nt')?.remove();
    const el = document.createElement('span');
    el.id = 'nt';
    el.dataset.level = n ? n.level : 'none';
    el.textContent = n ? n.text : '';
    el.title = n ? n.detail : '';
    document.body.appendChild(el);
  }, margin);
  return page.locator('#nt');
}

test('real shortfall in the order\'s own wallet still shows the red blocker', async ({ page }) => {
  const el = await render(page, { ok: false, blocked: [{ code: 'MARGIN_SHORTFALL',
    reason: 'Required margin ₹263,171 exceeds available ₹141,002 (shortfall ₹122,169)', fix: 'Add margin' }],
    diagnostics: { margin_wallet: 'commodity' } });
  await expect(el).toHaveAttribute('data-level', 'err');
  await expect(el).toContainText('exceeds available');
});

test('wallet mismatch (commodity order vs equity wallet): advisory, never "exceeds available"', async ({ page }) => {
  const el = await render(page, { ok: true, blocked: [], diagnostics: {
    basket_margin_used: 262856, available_margin: null, margin_wallet: 'equity',
    margin_advisory: 'Estimate: required ₹262,856 vs ₹141,002 in the equity wallet (not the commodity wallet) — broker has the final say at placement' } });
  await expect(el).toHaveAttribute('data-level', 'info');
  await expect(el).toContainText('broker has final say');
  await expect(el).not.toContainText('exceeds available');
  await expect(el).toHaveAttribute('title', /equity wallet/);
});

test('offset-book short add: unresolved available yields no red shortfall notice', async ({ page }) => {
  const el = await render(page, { ok: true, blocked: [], diagnostics: {
    basket_margin_used: 262856, available_margin: null, margin_shortfall: null, margin_wallet: 'equity',
    margin_advisory: 'Estimate: required ₹262,856 ...' } });
  await expect(el).not.toHaveAttribute('data-level', 'err');
  await expect(el).not.toContainText('Required margin');
});
