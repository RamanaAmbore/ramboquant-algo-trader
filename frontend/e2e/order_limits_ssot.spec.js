/**
 * order_limits_ssot.spec.js (#45): the shipped orderLimits module (backend-exported
 * caps and status sets) is loaded in the page with every API mocked, and its
 * results are rendered and asserted on the DOM. MCX 21 lots must be refused in
 * the UI, MCX 20 must pass, EXPIRED must clear an order.
 */
import { test, expect } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/', { waitUntil: 'domcontentloaded' });
});

async function probe(page) {
  return page.evaluate(async () => {
    const m = await import('/src/lib/data/orderLimits.js');
    const out = {
      mcx21: m.lotCapMessage(21, 100, true),
      mcx20: m.lotCapMessage(20, 100, true),
      fo6: m.lotCapMessage(6, 50, false),
      expired: m.isTerminalStatus('EXPIRED'),
    };
    document.getElementById('ol')?.remove();
    const el = document.createElement('div');
    el.id = 'ol';
    el.textContent = JSON.stringify(out);
    document.body.appendChild(el);
    return out;
  });
}

test('MCX 21 lots refused at the UI, 20 passes, F&O 6 refused, EXPIRED terminal', async ({ page }) => {
  await probe(page);
  const txt = JSON.parse(await page.locator('#ol').textContent());
  expect(txt.mcx21).toContain('20-lot safety cap');
  expect(txt.mcx20).toBeNull();
  expect(txt.fo6).toContain('5-lot safety cap');
  expect(txt.expired).toBe(true);
});
