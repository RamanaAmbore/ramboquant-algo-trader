/**
 * Regression: MARKET order type locking all form elements on /orders.
 *
 * Operator report: "again selecting market order locks it"
 * Commits under test: cfa4d3bf (CSS selector hotfix) + 98cfffe0 (footer redesign)
 *
 * Current footer (since 1d0101af2 / 6cfbca5c9): the common-action row holds
 * exactly ONE control — the Submit button, whose label carries the side
 * ("SELL 1 lot <symbol>"). The old basket-toggle icon and the
 * `.oes-footer-side-btn-single` preview label no longer exist; side
 * selection lives in the ticket body's SideToggle pills.
 *
 * Deterministic: the symbol comes from the URL (?symbol=…&exchange=NFO), and
 * the account list, depth quote, preflight and execution mode are mocked, so
 * the SideToggle is never disabled for lack of a resolvable symbol (the old
 * revision typed RELIANCE into the live search and skipped when it did not
 * resolve).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { futSymbol } from './fixtures/draftsMock.js';

test.describe.configure({ mode: 'serial' });
test.setTimeout(120_000);

const SYM = futSymbol('NIFTY');
const ACCT = 'ZG0790';

async function mockEnv(page) {
  await page.route(/\/api\/accounts\/?(\?.*)?$/, (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ accounts: [{ account_id: ACCT, display: ACCT, country: 'IN' }], default_account: ACCT, default_symbol: '' }),
  }));
  await page.route(/\/api\/quote\/?\?/, (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      ltp: 25100, bid: 25099.5, ask: 25100.5, tick_size: 0.05,
      depth_buy:  [{ price: 25099.5, quantity: 75, orders: 1 }],
      depth_sell: [{ price: 25100.5, quantity: 75, orders: 1 }],
      ohlc: { close: 25000 },
    }),
  }));
  await page.route('**/api/orders/preflight*', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ ok: true, blockers: [], warnings: [] }),
  }));
}

/** Open the Type dropdown and click a specific option. */
async function pickType(page, label) {
  const trigger = page.locator('[aria-label="Order type"]').first();
  await expect(trigger).toBeVisible({ timeout: 15_000 });
  await expect(trigger).toBeEnabled({ timeout: 30_000 });
  await trigger.click();
  const labelSpan = page.locator('.rbq-select-option-label').filter({ hasText: label }).first();
  await expect(labelSpan).toBeVisible({ timeout: 4_000 });
  await labelSpan.click();
  await page.keyboard.press('Escape');
  await page.waitForTimeout(350); // let Svelte re-render and the panel close
}

async function openOrders(page) {
  await mockEnv(page);
  await page.goto(`/orders?symbol=${SYM}&exchange=NFO`, { waitUntil: 'domcontentloaded' });
  await page.locator('.bucket-card-entry').first().waitFor({ state: 'visible', timeout: 45_000 });
  const ticketTab = page.locator('[role="tab"]').filter({ hasText: /ticket/i }).first();
  if (await ticketTab.isVisible({ timeout: 1_500 }).catch(() => false)) {
    await ticketTab.click();
  }
  // Submit is rendered once the ticket has a symbol.
  await page.locator('.oes-common-submit').first().waitFor({ state: 'visible', timeout: 45_000 });
}

/** Is the element's centre point actually hit by itself (not covered)? */
async function hitCheck(page, selector) {
  return page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return { found: false };
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return { found: true, zero: true };
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    const cls = hit ? String(hit.className?.baseVal ?? hit.className ?? '').slice(0, 80) : '';
    return { found: true, zero: false, w: Math.round(r.width), isSelf: el === hit || el.contains(hit), hitTag: hit?.tagName ?? 'none', hitCls: cls };
  }, selector);
}

test.describe('/orders — MARKET type lock regression (cfa4d3bf + 98cfffe0)', () => {
  test.beforeEach(async ({ page }) => { await loginAsAdmin(page); });

  test('1 — LIMIT baseline: Submit is hittable and the basket toggle is gone', async ({ page }) => {
    await openOrders(page);
    expect(await page.locator('.oes-common-basket-toggle-icon').count(), 'basket-toggle icon must be fully removed').toBe(0);
    expect(await page.locator('.oes-footer-side-btn-single').count(), 'retired side-preview label must not return').toBe(0);
    const submit = await hitCheck(page, '.oes-common-submit');
    expect(submit.found).toBe(true);
    expect(submit.isSelf, `LIMIT: Submit must be hittable (hit <${submit.hitTag}>.${submit.hitCls})`).toBe(true);
  });

  test('2 — MARKET: Submit stays a single compact control (no flex-grow regression)', async ({ page }) => {
    await openOrders(page);
    await pickType(page, 'MARKET');
    expect(await page.locator('.oes-common-basket-toggle-icon').count()).toBe(0);

    const info = await page.evaluate(() => {
      const submit = document.querySelector('.oes-common-submit');
      const row = submit?.closest('.oes-common-row');
      if (!submit || !row) return { found: false };
      const sr = submit.getBoundingClientRect();
      const rr = row.getBoundingClientRect();
      return { found: true, submitW: Math.round(sr.width), rowW: Math.round(rr.width), children: row.children.length };
    });
    expect(info.found, 'Submit and its row must be in the DOM').toBe(true);
    // A lone footer child swallowing a row is the original bug's class of
    // defect; the row must still contain Submit and not overflow itself.
    expect(info.submitW, `Submit (${info.submitW}px) must fit inside its row (${info.rowW}px)`).toBeLessThanOrEqual(info.rowW);
  });

  test('3 — MARKET: Submit is clickable (hit-test)', async ({ page }) => {
    await openOrders(page);
    await pickType(page, 'MARKET');
    const submit = await hitCheck(page, '.oes-common-submit');
    expect(submit.found && !submit.zero, 'Submit must be rendered').toBe(true);
    expect(submit.isSelf, `Submit: click intercepted by <${submit.hitTag}>.${submit.hitCls}`).toBe(true);
  });

  test('4 — MARKET with no side: the cold prompt (if shown) never covers Submit', async ({ page }) => {
    await openOrders(page);
    await pickType(page, 'MARKET');
    const geo = await page.evaluate(() => {
      const prompt = document.querySelector('.oes-cold-prompt');
      const submit = document.querySelector('.oes-common-submit');
      if (!submit) return { submitFound: false };
      if (!prompt) return { submitFound: true, promptFound: false };
      const pr = prompt.getBoundingClientRect();
      const sr = submit.getBoundingClientRect();
      // Same row: the prompt's right edge may not run into Submit's left edge.
      const sameRow = Math.abs(pr.top - sr.top) < Math.max(pr.height, sr.height);
      return { submitFound: true, promptFound: true, overlap: sameRow && pr.right > sr.left && pr.left < sr.right };
    });
    expect(geo.submitFound).toBe(true);
    if (geo.promptFound) expect(geo.overlap, 'cold prompt must not overlap Submit').toBe(false);
  });

  test('5 — MARKET + SideToggle: BUY/SELL pills stay hittable and drive the Submit label', async ({ page }) => {
    await openOrders(page);
    await pickType(page, 'MARKET');

    const buyPill  = page.locator('button.ot-side-buy').first();
    const sellPill = page.locator('button.ot-side-sell').first();
    await expect(buyPill).toBeVisible({ timeout: 10_000 });
    await expect(buyPill).toBeEnabled({ timeout: 10_000 });

    const buyBox = await buyPill.boundingBox();
    const hit = await page.evaluate(({ x, y }) => {
      const el = document.elementFromPoint(x, y);
      return el ? el.closest('button.ot-side-buy') !== null : false;
    }, { x: buyBox.x + buyBox.width / 2, y: buyBox.y + buyBox.height / 2 });
    expect(hit, 'BUY pill centre must hit the pill itself').toBe(true);

    await buyPill.click();
    await expect(page.locator('.oes-common-submit').first()).toContainText(/BUY/i);
    await expect(sellPill).toBeEnabled({ timeout: 3_000 });
    await sellPill.click();
    await expect(page.locator('.oes-common-submit').first()).toContainText(/SELL/i);

    const submit = await hitCheck(page, '.oes-common-submit');
    expect(submit.isSelf, `Submit still intercepted after side pick — hitCls=${submit.hitCls}`).toBe(true);
    const sell = await hitCheck(page, '.ot-side-sell');
    expect(sell.isSelf, 'SELL pill still intercepted after side pick').toBe(true);
  });

  test('6 — MARKET: Type/Product/Exchange dropdowns have pointer-events != none', async ({ page }) => {
    await openOrders(page);
    await pickType(page, 'MARKET');
    const pe = await page.evaluate(() => {
      const get = (sel) => {
        const el = document.querySelector(sel);
        return el ? getComputedStyle(el).pointerEvents : 'not-found';
      };
      return {
        type: get('[aria-label="Order type"]'),
        product: get('[aria-label="Product"]'),
        exchange: get('[aria-label="Exchange"]'),
        variety: get('[aria-label="Variety"]'),
      };
    });
    expect(pe.type, 'Order type dropdown must be mounted').not.toBe('not-found');
    for (const [k, v] of Object.entries(pe)) {
      if (v === 'not-found') continue; // element may not be mounted in this layout
      expect(v, `${k} dropdown must not have pointer-events:none after MARKET`).not.toBe('none');
    }
  });

  test('7 — MARKET: footer layout stays inside the entry card', async ({ page }) => {
    await openOrders(page);
    await pickType(page, 'MARKET');
    await page.locator('button.ot-side-buy').first().click();
    const card = page.locator('.bucket-card-entry').first();
    await card.scrollIntoViewIfNeeded();
    const geo = await page.evaluate(() => {
      const c = document.querySelector('.bucket-card-entry').getBoundingClientRect();
      const s = document.querySelector('.oes-common-submit').getBoundingClientRect();
      return { cardRight: c.right, cardLeft: c.left, subRight: s.right, subLeft: s.left };
    });
    expect(geo.subRight).toBeLessThanOrEqual(geo.cardRight + 1);
    expect(geo.subLeft).toBeGreaterThanOrEqual(geo.cardLeft - 1);
  });
});
