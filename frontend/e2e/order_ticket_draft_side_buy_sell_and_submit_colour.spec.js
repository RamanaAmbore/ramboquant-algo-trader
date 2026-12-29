/**
 * order_ticket_draft_side_buy_sell_and_submit_colour.spec.js
 *
 * Operator: "when you are placing draft order, you always show only buy or
 * sell options. and submit button should have draft color to keep them in
 * sync and make sure the submit is for draft order."
 *
 * A prior read-only investigation found three gaps:
 *
 * 1. `SideToggle.svelte` (the actual rendered BUY/SELL pills) derives its
 *    displayed labels purely from the `currentQty` prop OrderTicket.svelte
 *    passes it. While Draft mode is on, that prop was still the REAL held
 *    quantity, so the toggle kept showing "ADD/BUY"/"CLOSE/SELL" for a
 *    hypothetical draft leg. Fix: OrderTicket.svelte now passes
 *    `currentQty={draftMode ? 0 : _effCurrentQty}` — forcing SideToggle's own
 *    `sideLabels` derivation to the plain-BUY/SELL branch while drafting,
 *    regardless of what's actually held. OrderTicket's OWN (separate, mostly
 *    dead) `sideLabels` derived got the same `draftMode` check for
 *    consistency, but does NOT drive the visible toggle — see the source-scan
 *    tests below for why.
 *
 * 2. The shared Submit button operators actually click —
 *    `SymbolPanel.svelte`'s `.oes-common-submit` (used by BOTH the Ticket
 *    tab's single-order submit and the Chain tab's basket submit, same DOM
 *    element) — had no draft-mode colour at all; it stayed green/red/sky
 *    (buy/sell/basket) the whole time Draft was on, with zero visual signal
 *    that nothing would reach the broker. Fix: a new `oes-common-submit-draft`
 *    class, bound to `_sharedDraftMode` (the identical flag that gates the
 *    real no-broker-call draft behaviour in both OrderTicket's `submit()` and
 *    SymbolPanel's `submitBasket()`), overrides the colour to the app-wide
 *    muted-slate "DRAFT" palette (`rgba(126,151,184,...)`, dashed border — the
 *    same convention as app.css's `.mode-pill-draft`), via the same two-class-
 *    selector-specificity trick already used for `.oes-common-submit-depth-
 *    pending`.
 *
 * 3. `OrderTicket.svelte`'s OWN internal footer Submit button
 *    (`.ot-submit.ot-submit-draft`, violet — a THIRD, different draft colour)
 *    is confirmed DEAD CODE: OrderTicket is imported only by SymbolPanel.svelte
 *    (repo-wide grep), and every real mount path sets
 *    `actionsHidden={actionsHidden || showCommonActions}` with
 *    `showCommonActions` defaulting to `true` (and the one external caller,
 *    `/orders` page, passing it explicitly `true` too) — so OrderTicket's own
 *    `{#if !actionsHidden}` footer never renders. Left untouched per the
 *    "don't touch unreachable code" instruction; pinned here so it's not
 *    mistaken for the live button in a future change.
 *
 * Scope: Draft mode's own styling/labels only. Non-draft buy/sell colouring
 * and ADD/CLOSE-qualified labels (test group 3 below) are a regression pin,
 * not a change. Chase/Hedge toggle logic is untouched (separate feature).
 *
 * Driving a real Chain-tab leg stage needs live quotes + a logged-in session
 * + a real option chain — documented elsewhere in this suite
 * (chain_draft_toggle_on_expiry_row.spec.js, chain_hedge_draft_mutual_
 * exclusivity.spec.js) as impractical in CI. The Chain-tab half of gap #2 is
 * therefore covered by a structural proof (same source test shows there is
 * only ONE `.oes-common-submit` button, with an onclick that branches on
 * `_activeTab` for both tabs) rather than a second live Chain-tab drive.
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import path from 'path';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const DIR = import.meta.dirname ?? new URL('.', import.meta.url).pathname;
const ORDER_TICKET_PATH = path.resolve(DIR, '../src/lib/order/OrderTicket.svelte');
const SYMBOL_PANEL_PATH = path.resolve(DIR, '../src/lib/SymbolPanel.svelte');

// ──────────────────────────────────────────────────────────────────
// Source-scan — structural guarantees, no browser/server needed.
// ──────────────────────────────────────────────────────────────────

test.describe('Draft-mode side toggle + Submit colour — source-scan', () => {
  let ticketSrc = '';
  let panelSrc = '';

  test.beforeAll(() => {
    // .ot-submit-draft CSS moved into TicketFooterActions.svelte (2026-12-21 split); appended after the parent.
    ticketSrc = readFileSync(ORDER_TICKET_PATH, 'utf8')
      + '\n' + readFileSync(path.resolve(path.dirname(ORDER_TICKET_PATH), 'TicketFooterActions.svelte'), 'utf8');
    // Common action footer markup/CSS lives in SymbolPanelFooter.svelte — scan both.
    panelSrc = readFileSync(SYMBOL_PANEL_PATH, 'utf8') + '\n'
      + readFileSync(path.resolve(DIR, '../src/lib/SymbolPanelFooter.svelte'), 'utf8');
  });

  test('OrderTicket forces currentQty to 0 for SideToggle while draftMode is on — the real fix for the visible BUY/SELL pills', () => {
    expect(ticketSrc).toMatch(/<SideToggle\b[\s\S]*?currentQty=\{draftMode \? 0 : _effCurrentQty\}/);
  });

  test("OrderTicket's own sideLabels derived also checks draftMode first, before any _effCurrentQty branch (kept for consistency)", () => {
    const block = ticketSrc.match(/const sideLabels = \$derived\.by\(\(\) => \{[\s\S]*?\n  \}\);/)?.[0] ?? '';
    expect(block).toMatch(/if \(draftMode\) \{/);
    const draftIdx = block.indexOf('if (draftMode)');
    const qtyIdx = block.indexOf('if (!_effCurrentQty');
    expect(draftIdx).toBeGreaterThan(-1);
    expect(qtyIdx).toBeGreaterThan(-1);
    expect(draftIdx).toBeLessThan(qtyIdx);
  });

  test('the shared Submit button carries a draft class keyed on _sharedDraftMode — the identical flag that gates the real no-broker-call draft behaviour', () => {
    expect(panelSrc).toMatch(/class:oes-common-submit-draft=\{_sharedDraftMode\}/);
  });

  test('draft mode keeps the normal buy/sell/basket colours: no slate override rule, no dashed border; the circled-D prefix is the only marker', () => {
    // Issue #24: the draft button looks like the normal order button; the
    // only draft marker is the shared `.draft-d-prefix` circled "D".
    expect(panelSrc).not.toMatch(/\.oes-common-submit\.oes-common-submit-draft\s*\{/);
    expect(panelSrc).not.toMatch(/border-style:\s*dashed/);
    expect(panelSrc).toMatch(/class:draft-d-prefix=\{_sharedDraftMode && !_isModifyTicket\}/);
    const css = readFileSync(path.resolve(DIR, '../src/app.css'), 'utf8');
    const rule = css.match(/\.draft-d-prefix::before\s*\{([\s\S]*?)\}/)?.[1] ?? '';
    expect(rule).toMatch(/content:\s*'D'/);
    expect(rule).toMatch(/border:\s*1px solid currentColor/);
    expect(rule).toMatch(/border-radius:\s*50%/);
    expect(rule).toMatch(/font-size:\s*0\.9em/);
  });

  test('the draft class binding sits on the ONE shared button whose onclick serves both the Ticket submit and the Chain basket submit', () => {
    // There is a single <button class="oes-common-submit"> in SymbolPanel —
    // not a per-tab copy — so proving the binding is present here proves
    // both tabs get the treatment.
    // The button markup now lives in SymbolPanelFooter.svelte; its onclick body is
    // passed in from SymbolPanel.svelte as `onSubmitClick={async () => {...}}` — scan both.
    const btnBlock = (panelSrc.match(/<button type="button" class="oes-common-submit"[\s\S]*?onclick=\{onSubmitClick\}>\{basketSubmitting/)?.[0] ?? '')
      + (panelSrc.match(/onSubmitClick=\{async \(\) => \{[\s\S]*?\}\} \/>/)?.[0] ?? '');
    expect(btnBlock).not.toBe('');
    expect(btnBlock).toMatch(/class:oes-common-submit-draft=\{_sharedDraftMode\}/);
    expect(btnBlock).toMatch(/_activeTab === 'chain'/);
    expect(btnBlock).toMatch(/_activeTab === 'ticket'/);
    expect(btnBlock).toMatch(/submitBasket\(\)/);
    expect(btnBlock).toMatch(/_modalFireSubmit\(\)/);
  });

  test("OrderTicket's own footer (TicketFooterActions) keeps buy/sell colours in draft and carries the same D prefix", () => {
    // The shared footer is what operators see (SymbolPanel passes
    // actionsHidden={actionsHidden || showCommonActions}); the ticket's own
    // footer follows the same visual rule so the two can never disagree.
    expect(panelSrc).toMatch(/actionsHidden=\{actionsHidden \|\| showCommonActions\}/);
    expect(panelSrc).toMatch(/showCommonActions\s*=\s*true,/);
    expect(ticketSrc).toMatch(/\{#if !actionsHidden\}/);
    expect(ticketSrc).toMatch(/class:draft-d-prefix=\{draftMode\}/);
    expect(ticketSrc).toMatch(/class:ot-submit-buy=\{_side === 'BUY' && !\(!_isDemo && !draftMode && _depthPending\)\}/);
    expect(ticketSrc).toMatch(/class:ot-submit-sell=\{_side === 'SELL' && !\(!_isDemo && !draftMode && _depthPending\)\}/);
    // The old violet draft override is gone.
    expect(ticketSrc).not.toMatch(/\.ot-submit\.ot-submit-draft \{/);
  });

  test('regression pin: draft OFF keeps buy/sell/basket flavour resolution and ADD/CLOSE-qualified side labels exactly as before', () => {
    const flavorBlock = panelSrc.match(/const _submitFlavor = \$derived\.by\(\(\) => \{[\s\S]*?\n  \}\);/)?.[0] ?? '';
    expect(flavorBlock).toMatch(/return 'basket';/);
    expect(flavorBlock).toMatch(/return _modalSide === 'BUY' \? 'buy' : 'sell';/);
    expect(flavorBlock).not.toMatch(/'draft'/);

    const sideBlock = ticketSrc.match(/const sideLabels = \$derived\.by\(\(\) => \{[\s\S]*?\n  \}\);/)?.[0] ?? '';
    expect(sideBlock).toMatch(/ADD\/BUY/);
    expect(sideBlock).toMatch(/CLOSE\/SELL/);
    expect(sideBlock).toMatch(/CLOSE\/BUY/);
    expect(sideBlock).toMatch(/ADD\/SELL/);
  });
});

// ──────────────────────────────────────────────────────────────────
// Live — real browser, drives the actual Ticket tab (Chain tab's
// identical button is covered structurally above; see file header).
// ──────────────────────────────────────────────────────────────────

const ACCOUNT = 'TEST001';
// Live-expiry NFO call — F&O only (Draft never shows for an equity symbol).
const SYMBOL = 'NIFTY26DEC24000CE';
const LOT_SIZE = 50;

/** Held long: 50 contracts (one lot) of SYMBOL in ACCOUNT, NRML. */
const HELD_LONG_ROW = {
  account: ACCOUNT,
  tradingsymbol: SYMBOL,
  exchange: 'NFO',
  product: 'NRML',
  quantity: LOT_SIZE,
  qty: LOT_SIZE,
  average_price: 120,
  last_price: 125,
  pnl: 250,
};

/** Route-mock the positions feed so the held long is the only position. */
async function mockHeldLong(page) {
  await page.route('**/api/positions/**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        rows: [HELD_LONG_ROW],
        refreshed_at: new Date().toISOString(),
        as_of: null,
        stale_accounts: [],
      }),
    });
  });
}

/**
 * Load dashboard, force the positions store to fetch the mocked feed, then
 * open the ticket through the dev-only hook with the given prefill.
 * (Same pattern as order_ticket_currentqty_from_watchlist.spec.js.)
 */
async function openTicketWithPrefill(page, prefill) {
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

  const hooksReady = await page
    .waitForFunction(
      () =>
        typeof (/** @type {any} */ (window).__stores?.openOrderTicketModal) === 'function' &&
        typeof (/** @type {any} */ (window).__stores?.positionsStore?.load) === 'function',
      null,
      { timeout: 15_000 },
    )
    .then(() => true)
    .catch(() => false);
  // The dev build always carries the __stores hooks; their absence is a broken
  // build, which must fail here rather than skip the colour assertions.
  expect(hooksReady, 'window.__stores test hooks present in this build').toBe(true);

  // load() resolves with the rows parsed. No waitForResponse: a forced load can join
  // an in-flight book request (api.js shares them), so no new response may arrive.
  await page.evaluate(() =>
    /** @type {any} */ (window).__stores.positionsStore.load({ force: true }),
  );

  await page.evaluate((p) => {
    /** @type {any} */ (window).__stores.openOrderTicketModal(p);
  }, prefill);

  const modal = page.locator('.oes-modal').first();
  await expect(modal).toBeVisible({ timeout: 8_000 });
}

test.describe('Draft mode collapses the side toggle to plain BUY/SELL and colours Submit slate — mocked positions', () => {
  test.setTimeout(90_000);

  test('Draft OFF (control): held long still shows CLOSE/SELL + ADD/BUY, Submit is buy/sell-coloured — unaffected baseline', async ({ page }) => {
    await mockHeldLong(page);
    await loginAsAdmin(page);

    await openTicketWithPrefill(page, {
      symbol: SYMBOL,
      exchange: 'NFO',
      side: 'SELL',
      qty: LOT_SIZE,
      lotSize: LOT_SIZE,
      account: ACCOUNT,
      accounts: [ACCOUNT],
      currentQty: LOT_SIZE,
      action: 'open',
    });

    const sellBtn = page.locator('.oes-modal .ot-side-btn.ot-side-sell').first();
    const buyBtn = page.locator('.oes-modal .ot-side-btn.ot-side-buy').first();
    await expect(sellBtn, 'SELL pill must render').toBeVisible({ timeout: 8_000 });
    await expect(buyBtn, 'BUY pill must render').toBeVisible({ timeout: 8_000 });
    expect(((await sellBtn.textContent()) || '').trim()).toBe('CLOSE/SELL');
    expect(((await buyBtn.textContent()) || '').trim()).toBe('ADD/BUY');

    const submitBtn = page.locator('.oes-common-submit').first();
    await expect(submitBtn, 'shared Submit button must render').toBeVisible({ timeout: 8_000 });
    const classes = (await submitBtn.getAttribute('class')) || '';
    expect(classes).not.toContain('oes-common-submit-draft');
  });

  test('Draft ON: side toggle shows plain BUY/SELL even though the real position is held', async ({ page }) => {
    await mockHeldLong(page);
    await loginAsAdmin(page);

    await openTicketWithPrefill(page, {
      symbol: SYMBOL,
      exchange: 'NFO',
      side: 'SELL',
      qty: LOT_SIZE,
      lotSize: LOT_SIZE,
      account: ACCOUNT,
      accounts: [ACCOUNT],
      currentQty: LOT_SIZE,
      action: 'open',
    });

    // Sanity baseline before toggling Draft — confirms the mocked position
    // really does drive ADD/CLOSE qualification in this environment.
    const sellBtnBefore = page.locator('.oes-modal .ot-side-btn.ot-side-sell').first();
    await expect(sellBtnBefore).toBeVisible({ timeout: 8_000 });
    expect(((await sellBtnBefore.textContent()) || '').trim()).toBe('CLOSE/SELL');

    const draftCheckbox = page.locator('.oes-modal .ot-draft-toggle input[type="checkbox"]').first();
    // The held-long fixture always qualifies for the DRAFT toggle; a missing
    // toggle is a regression and must fail, not skip.
    await expect(draftCheckbox, 'DRAFT toggle rendered for the held long').toBeVisible({ timeout: 8_000 });
    await draftCheckbox.click();

    const sellBtnAfter = page.locator('.oes-modal .ot-side-btn.ot-side-sell').first();
    const buyBtnAfter = page.locator('.oes-modal .ot-side-btn.ot-side-buy').first();
    await expect(sellBtnAfter).toBeVisible({ timeout: 8_000 });
    const sellText = ((await sellBtnAfter.textContent()) || '').trim();
    const buyText = ((await buyBtnAfter.textContent()) || '').trim();
    expect(sellText, 'SELL must read plain, not CLOSE/SELL, once Draft is on').toBe('SELL');
    expect(buyText, 'BUY must read plain, not ADD/BUY, once Draft is on').toBe('BUY');
  });

  test('Draft ON: the shared Submit keeps the normal SELL colour with a solid border and a circled-D prefix', async ({ page }) => {
    await mockHeldLong(page);
    await loginAsAdmin(page);

    await openTicketWithPrefill(page, {
      symbol: SYMBOL,
      exchange: 'NFO',
      side: 'SELL',
      qty: LOT_SIZE,
      lotSize: LOT_SIZE,
      account: ACCOUNT,
      accounts: [ACCOUNT],
      currentQty: LOT_SIZE,
      action: 'open',
    });

    const draftCheckbox = page.locator('.oes-modal .ot-draft-toggle input[type="checkbox"]').first();
    // The held-long fixture always qualifies for the DRAFT toggle; a missing
    // toggle is a regression and must fail, not skip.
    await expect(draftCheckbox, 'DRAFT toggle rendered for the held long').toBeVisible({ timeout: 8_000 });
    const submitBtn = page.locator('.oes-common-submit').first();
    await expect(submitBtn).toBeVisible({ timeout: 8_000 });
    await draftCheckbox.click();

    const classes = (await submitBtn.getAttribute('class')) || '';
    expect(classes, 'D prefix class must be present').toContain('draft-d-prefix');
    expect(classes, 'SELL flavour class is kept').toContain('oes-common-submit-sell');
    // Same colour coding as the non-draft SELL button: solid border, red.
    await expect(submitBtn).toHaveCSS('border-style', 'solid');
    await expect(submitBtn).toHaveCSS('border-color', 'rgba(248, 113, 113, 0.65)');
    // The circled D: pseudo-element text, the button's own colour, a round border.
    const pseudo = await submitBtn.evaluate((el) => {
      const b = getComputedStyle(el, '::before');
      return { content: b.content, radius: b.borderTopLeftRadius, color: b.color, btnColor: getComputedStyle(el).color };
    });
    expect(pseudo.content).toBe('"D"');
    expect(pseudo.radius).not.toBe('0px');
    expect(pseudo.color).toBe(pseudo.btnColor);
  });

});
