// Dropdown visual consistency: every picker shares the amber hover tint and the ✓
// checkmark on the selected option. The Automation Select is the reference; the
// Derivatives Underlying picker, the Add-to-Pulse symbol search and the navbar
// execution-mode picker must match it. Mocked behind the dead proxy (chart page env:
// pulse book, derivatives positions with an options-tier underlying, instruments,
// market status, sign-in).
import { test, expect } from '@playwright/test';
import { mockChartPageEnv } from './fixtures/chartPageEnv.js';
import { mockWatchlistApi } from './fixtures/watchlistMock.js';

const VIEWPORTS = [
  { label: 'desktop', width: 1280, height: 800 },
  { label: 'mobile', width: 360, height: 800 },
];

/** Read a computed style from `locator` once it has stopped transitioning: two
 *  consecutive reads agree. Replaces a fixed sleep after hover (the 0.06s CSS transition). */
async function settledStyle(locator, read) {
  let prev = null;
  await expect.poll(async () => {
    const cur = JSON.stringify(await locator.evaluate(read));
    const settled = cur === prev;
    prev = cur;
    return settled;
  }, { timeout: 3_000, message: 'computed style settles after the hover transition' }).toBe(true);
  return JSON.parse(prev);
}

/**
 * Open the Automation page's "Agent kind" Select (the reference) and read its hover
 * and selected-checkmark treatment from computed style. Leaves the dropdown closed.
 */
async function readSelectReference(page) {
  await page.goto('/automation', { waitUntil: 'domcontentloaded' });
  const trigger = page.locator('button[aria-label="Agent kind"]').first();
  await expect(trigger).toBeVisible({ timeout: 20_000 });
  await trigger.click();

  const panel = page.locator('.rbq-select-panel').first();
  await expect(panel).toBeVisible({ timeout: 5_000 });

  const nonSelected = panel.locator('li.rbq-select-option:not(.rbq-select-option-selected)').first();
  await expect(nonSelected).toBeVisible({ timeout: 5_000 });
  await nonSelected.hover();
  const hover = await settledStyle(nonSelected, (el) => {
    const cs = getComputedStyle(el);
    const label = el.querySelector('.rbq-select-option-label');
    return {
      background: cs.backgroundColor,
      borderLeftColor: cs.borderLeftColor,
      labelColor: label ? getComputedStyle(label).color : cs.color,
    };
  });

  const selected = panel.locator('li.rbq-select-option-selected').first();
  await expect(selected, 'the reference Select marks its selected option').toHaveCount(1);
  const checkmark = await selected.evaluate((el) => {
    const before = getComputedStyle(el, '::before');
    return { content: before.content, color: before.color };
  });

  await page.keyboard.press('Escape');
  await expect(panel).toBeHidden({ timeout: 5_000 });
  return { hover, checkmark };
}

test.describe('Dropdown visual consistency — amber hover + ✓ checkmark', () => {
  test.beforeEach(async ({ page }) => {
    await mockChartPageEnv(page);
    // Watchlists feed the Add-to-Pulse modal (its list target and rows).
    await mockWatchlistApi(page);
    // The navbar mode chip offers its dropdown only on a non-prod branch; the dead proxy
    // would leave the branch unknown (no modes). Serve the dev branch's allowed modes.
    await page.route('**/api/admin/execution/mode', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', branch: 'dev', allowed_modes: ['paper', 'sim', 'shadow', 'replay'] }),
    }));
  });

  for (const vp of VIEWPORTS) {
    test(`Automation Select (reference) — amber hover tint + ✓ on selected [${vp.label}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const ref = await readSelectReference(page);
      // Hover must carry a non-transparent amber-family tint.
      expect(ref.hover.background).toMatch(/rgba?\(251,\s*191,\s*36/);
      expect(ref.hover.borderLeftColor).not.toBe('rgba(0, 0, 0, 0)');
      expect(ref.checkmark.content).toContain('✓');
    });

    test(`Derivatives Underlying picker — tier-coloured row turns amber on hover [${vp.label}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const ref = await readSelectReference(page);

      await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
      const trigger = page.locator('.opt-und-row button[aria-haspopup="listbox"]').first();
      await expect(trigger).toBeVisible({ timeout: 20_000 });
      await trigger.click();
      const panel = page.locator('.rbq-select-panel').first();
      await expect(panel).toBeVisible({ timeout: 5_000 });

      // The mocked book holds an options-tier underlying (CE/PE positions), so the tier
      // row must render: its rest colour is asserted against the hover target below.
      const optionsTierLabel = panel.locator("span.rbq-select-option-label[data-hint='options']").first();
      await expect(optionsTierLabel, 'an options-tier underlying is in the mocked book').toHaveCount(1);
      const restColor = await optionsTierLabel.evaluate((el) => getComputedStyle(el).color);
      // A keyboard-highlighted options row already carries the amber text by design, so its
      // rest colour equals the hover amber; otherwise the resting row keeps the cyan tier colour.
      const optionRow = optionsTierLabel.locator('xpath=ancestor::li[1]');
      const isHighlighted = await optionRow.evaluate((el) => el.classList.contains('rbq-select-option-hl'));
      if (isHighlighted) {
        expect(restColor).toBe(ref.hover.labelColor);
      } else {
        expect(restColor).not.toBe(ref.hover.labelColor);
      }

      await optionRow.hover();
      // The fix: on hover the tier-colour label turns the SAME amber the reference Select uses.
      const hoverColor = await settledStyle(optionsTierLabel, (el) => getComputedStyle(el).color);
      expect(hoverColor).toBe(ref.hover.labelColor);

      await page.keyboard.press('Escape');
    });

    test(`SymbolSearchInput (AddToPulseModal) — hover tint matches reference, active pin shows ✓ [${vp.label}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const ref = await readSelectReference(page);

      await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
      const addBtn = page.locator('[aria-label="Add to watchlist"]:visible').first();
      await expect(addBtn).toBeVisible({ timeout: 20_000 });
      await addBtn.click();
      const modal = page.locator('[role="dialog"][aria-label="Add to Pulse"]');
      await expect(modal).toBeVisible({ timeout: 5_000 });

      const symInput = modal.locator('input[placeholder*="Symbol"]').first();
      await expect(symInput).toBeVisible();
      await symInput.click();

      const dropRows = modal.locator('.ssi-drop .ssi-row');
      await expect(dropRows.first(), 'the symbol search lists rows from the mocked instruments').toBeVisible({ timeout: 10_000 });
      const firstRow = dropRows.first();
      await firstRow.hover();
      const hoverStyle = await settledStyle(firstRow, (el) => {
        const cs = getComputedStyle(el);
        return { background: cs.backgroundColor, borderLeftColor: cs.borderLeftColor };
      });
      expect(hoverStyle.background).toBe(ref.hover.background);
      expect(hoverStyle.borderLeftColor).toBe(ref.hover.borderLeftColor);

      // Active-pin ✓: `.ssi-row-active` renders live only for a pin whose label stays below
      // `minChars` on reopen, which is not reproducible deterministically. Verify the ✓ rule
      // ships in the page's live stylesheet: it still fails if the CSS regresses or never loads.
      const activeMarkerRule = await page.evaluate(() => {
        for (const sheet of document.styleSheets) {
          let rules;
          try { rules = sheet.cssRules; } catch (_) { continue; }
          for (const rule of rules || []) {
            if (rule.selectorText?.includes('ssi-row-active') && rule.selectorText.includes('::before')) {
              return rule.cssText;
            }
          }
        }
        return null;
      });
      expect(activeMarkerRule).not.toBeNull();
      expect(activeMarkerRule).toContain('✓');
    });

    test(`Navbar execution-mode picker — amber hover, ✓ on active mode, per-mode text colour kept [${vp.label}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const ref = await readSelectReference(page);

      await page.goto('/automation', { waitUntil: 'domcontentloaded' });
      // Both the desktop and mobile trigger exist in the DOM (CSS decides which is visible);
      // filter to the one visible at the current viewport.
      const trigger = page.locator('button.mode-trigger:visible').first();
      await expect(trigger).toBeVisible({ timeout: 20_000 });
      await trigger.click();
      const dropdown = page.locator('ul.mode-combo-dropdown').first();
      await expect(dropdown).toBeVisible({ timeout: 5_000 });

      const items = dropdown.locator('button.mode-combo-item');
      expect(await items.count()).toBeGreaterThan(0);

      // A non-active item's hover background and left edge match the reference; its per-mode
      // TEXT colour is kept (never the reference's amber text) — a safety-critical colour.
      const nonActive = dropdown.locator('button.mode-combo-item:not(.mode-combo-item-active)').first();
      await expect(nonActive, 'a non-active mode item is present').toHaveCount(1);
      const restColor = await nonActive.evaluate((el) => getComputedStyle(el).color);
      await nonActive.hover();
      const hover = await settledStyle(nonActive, (el) => {
        const cs = getComputedStyle(el);
        return { background: cs.backgroundColor, borderLeftColor: cs.borderLeftColor, color: cs.color };
      });
      expect(hover.background).toBe(ref.hover.background);
      expect(hover.borderLeftColor).toBe(ref.hover.borderLeftColor);
      expect(hover.color).toBe(restColor);

      // The active (current) mode carries the ✓ marker.
      const active = dropdown.locator('button.mode-combo-item.mode-combo-item-active').first();
      await expect(active, 'one mode is active').toHaveCount(1);
      const before = await active.evaluate((el) => getComputedStyle(el, '::before').content);
      expect(before).toContain('✓');

      await page.keyboard.press('Escape');
    });
  }
});
