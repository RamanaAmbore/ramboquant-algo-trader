/**
 * addtopulse_symbol_search_input.spec.js
 *
 * AddToPulseModal (/pulse "Add to watchlist" popup) now uses the
 * canonical `$lib/SymbolSearchInput` component for its symbol picker
 * instead of a bespoke `.search-typeahead` input + result list — the
 * same component SymbolPanel.svelte / ChartWorkspace.svelte use for
 * order entry. This spec covers the swap end-to-end:
 *
 *   1. Open the modal (header "+" button, and the `/` shortcut).
 *   2. Type a partial symbol → SymbolSearchInput's own result rows
 *      (`.ssi-row` inside `.ssi-drop`) render — NOT the old
 *      `.search-typeahead-item` markup.
 *   3. Pick a result row → confirm it lands in a watchlist (either
 *      directly, or via the F&O option-chain picker's Spot/EQ
 *      quick-add, both of which are real downstream paths for a
 *      search pick — see MarketPulse.svelte's `pickFromTypeahead`).
 *
 * Watchlist API and the positions/holdings books are mocked
 * (fixtures/watchlistMock.js): the scratch list lives in memory, so a
 * failed run can never leave an e2e-ssi-* list behind on the shared
 * dev account, and a live holding cannot de-dupe the pick away.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockWatchlistApi, mockEmptyBooks } from './fixtures/watchlistMock.js';
import { mockInstrumentMaster } from './fixtures/instrumentMaster.js';

/** The real, current add-popup trigger. Several older specs in this
 *  directory reference a stale `[title*="Manage watchlist"]` selector
 *  that no longer exists in the markup (pre-existing drift, unrelated
 *  to this change) — use the actual `aria-label`/class instead. */
function addButtonLocator(page) {
  return page.locator('button.mp-add-btn, [aria-label="Add to watchlist"]').first();
}

/**
 * SymbolSearchInput searches the instrument master, which warms asynchronously
 * after /pulse mounts — a keystroke typed before the cache is warm yields no
 * dropdown. Re-type until the rows render instead of guessing a fixed delay.
 */
async function typeUntilRows(symInput, rows, text) {
  await expect(async () => {
    await symInput.fill('');
    await symInput.pressSequentially(text, { delay: 40 });
    await expect(rows.first()).toBeVisible({ timeout: 2000 });
  }).toPass({ timeout: 30_000 });
}

async function openModal(page) {
  const modal = page.locator('[role="dialog"][aria-label="Add to Pulse"]');
  await addButtonLocator(page).click();
  await expect(modal).toBeVisible({ timeout: 10_000 });
  return modal;
}

test.describe('AddToPulseModal — SymbolSearchInput integration', () => {
  /** @type {{ items: (id: number) => string[] }} */
  let wl;

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockEmptyBooks(page);
    await mockInstrumentMaster(page);
    wl = await mockWatchlistApi(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(addButtonLocator(page)).toBeVisible({ timeout: 20_000 });
  });

  test('opens via header "+" button', async ({ page }) => {
    const modal = await openModal(page);
    await expect(modal.locator('text=Manage watchlists')).toBeVisible();
  });

  test('opens via the "/" keyboard shortcut', async ({ page }) => {
    const modal = page.locator('[role="dialog"][aria-label="Add to Pulse"]');
    // The `/` listener attaches only after MarketPulse's cold-mount fan-out
    // resolves — retry the keypress until the listener is live instead of
    // sleeping for a fixed interval.
    await expect(async () => {
      await page.keyboard.press('/');
      await expect(modal).toBeVisible({ timeout: 2000 });
    }).toPass({ timeout: 40_000 });
  });

  test('symbol input auto-focuses, typing a partial symbol renders canonical SymbolSearchInput rows', async ({ page }) => {
    const modal = await openModal(page);

    const symInput = modal.locator('input[placeholder*="Symbol"]').first();
    await expect(symInput).toBeVisible();
    await expect(symInput).toBeFocused();

    // Old bespoke markup must be gone entirely.
    await expect(page.locator('.search-typeahead')).toHaveCount(0);
    await expect(page.locator('.search-typeahead-item')).toHaveCount(0);

    const rows = modal.locator('.ssi-drop .ssi-row');
    await typeUntilRows(symInput, rows, 'RELIANCE');
    const firstRowText = (await rows.first().textContent()) || '';
    expect(firstRowText.toUpperCase()).toContain('RELIANCE');
  });

  test('picking a search result adds the symbol to a scratch watchlist', async ({ page }) => {
    const modal = await openModal(page);

    // Point this add at a fresh scratch watchlist so the test never
    // touches the operator's real Pinned/Default lists.
    const listName = `e2e-ssi-${Date.now()}`;
    await modal.locator('[aria-label="Watchlist"]').click();
    await page.getByRole('option', { name: '+ New watchlist' }).click();
    await modal.locator('input[placeholder="New watchlist name"]').fill(listName);

    // The name input held focus a moment ago, so re-focus the symbol input and
    // type key-by-key (like a user) — a bare fill() right after the new-list
    // name edit does not reliably open SymbolSearchInput's dropdown.
    const symInput = modal.locator('input[placeholder*="Symbol"]').first();
    await symInput.click();
    const rows = modal.locator('.ssi-drop .ssi-row');
    await typeUntilRows(symInput, rows, 'RELIANCE');

    // Arm the response waits before the pick: creating the scratch list and
    // adding the symbol both happen inside the pick's async chain.
    const created = page.waitForResponse((r) =>
      r.request().method() === 'POST' && /\/api\/watchlist\/?$/.test(new URL(r.url()).pathname));
    await rows.first().click();

    // Two real downstream outcomes exist for a search pick (see
    // MarketPulse.svelte's pickFromTypeahead): the F&O option-chain
    // picker opens (RELIANCE has listed options), or the symbol is
    // added directly. Handle both so the test doesn't depend on
    // RELIANCE's F&O listing status staying constant over time.
    const optionPicker = page.locator('[aria-label="Pick option strike"]');
    if (await optionPicker.isVisible({ timeout: 3000 }).catch(() => false)) {
      await optionPicker.locator('[title*="Add the underlying NSE equity"], [title*="Add the spot index"]').click();
      await expect(optionPicker).toBeHidden({ timeout: 5000 });
    }

    const createdList = await (await created).json();
    expect(createdList.name).toBe(listName);
    // The pick lands in the scratch list — the mocked store is the source of
    // truth. The first ssi row is RELIANCE's nearest contract (future), so the
    // stored symbol is RELIANCE-rooted rather than the bare equity name.
    await expect.poll(() => wl.items(createdList.id).some((s) => s.startsWith('RELIANCE'))).toBe(true);

    // The scratch watchlist now exists — confirm via the Watchlist dropdown
    // and select it, then delete it (cleanup) — Delete appears once a
    // non-global list is the active selection.
    const modal2 = await openModal(page);
    await modal2.locator('[aria-label="Watchlist"]').click();
    await expect(page.getByRole('option', { name: listName })).toBeVisible({ timeout: 5000 });
    await page.getByRole('option', { name: listName }).click();
    const deleteBtn = modal2.locator('button:has-text("🗑 Delete")');
    await expect(deleteBtn).toBeVisible({ timeout: 5000 });
    await deleteBtn.click();
    await expect(modal2).toBeHidden({ timeout: 5000 });
  });

  test('Enter with no search match falls back to the manual Add button (typed-not-picked path)', async ({ page }) => {
    const modal = await openModal(page);
    const symInput = modal.locator('input[placeholder*="Symbol"]').first();
    const addBtn = modal.locator('button:has-text("Add")').first();

    // Button starts disabled — SymbolSearchInput only writes its own
    // bindable `value` on a pick, so typed-but-not-picked text must
    // still flow into the Add button's enabling state via the
    // wrapper's bubbled `oninput` (the fix this test guards).
    await expect(addBtn).toBeDisabled();
    await symInput.fill('ZZZNOTASYMBOL');
    await expect(addBtn).toBeEnabled();
  });
});
