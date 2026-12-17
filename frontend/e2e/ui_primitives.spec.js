// Browser coverage for the Sprint 2 phase-A shared primitives: Pill.svelte, Switch.svelte,
// Notice.svelte, ModalShell.svelte (size prop), icons (TrendIcon.svelte, CloseIcon.svelte,
// ExpandIcon.svelte), .algo-btn / .tabular / .pos / .neg utilities and the app.css tokens.
// Mount point: the unlinked /ui-primitives route (routes/ui-primitives/+page.svelte).
// No backend: every /api call is answered with {}.
import { test, expect } from '@playwright/test';

const WIDTHS = [320, 375, 1400];

async function open(page, width) {
  await page.setViewportSize({ width, height: 800 });
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/ui-primitives', { waitUntil: 'domcontentloaded' });
  await expect(page.getByTestId('dark')).toBeVisible();
}

const rgb = (loc, prop) => loc.evaluate((el, p) => getComputedStyle(el)[p], prop);

for (const width of WIDTHS) {
  test.describe(`ui primitives @${width}px`, () => {
    test('no horizontal overflow; pills, notices, icons, buttons render', async ({ page }) => {
      await open(page, width);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow).toBeLessThanOrEqual(0);

      const dark = page.getByTestId('dark');
      await expect(dark.getByTestId('pills').locator('.pill')).toHaveCount(8);
      // tone colours: long = green, short = red, info = sky (#7dd3fc)
      expect(await rgb(dark.locator('.pill-long'), 'color')).toBe('rgb(74, 222, 128)');
      expect(await rgb(dark.locator('.pill-short'), 'color')).toBe('rgb(248, 113, 113)');
      expect(await rgb(dark.locator('.pill-info').first(), 'color')).toBe('rgb(125, 211, 252)');
      expect(await rgb(dark.locator('.pill-action'), 'color')).toBe('rgb(251, 191, 36)');
      // cream path swaps to the light palette
      expect(await rgb(page.getByTestId('cream').locator('.pill-long'), 'color')).toBe('rgb(21, 128, 61)');
      // Pill title renders an InfoHint chip
      await expect(dark.getByTestId('pills').locator('.info-btn')).toHaveCount(1);

      const notices = dark.getByTestId('notices').locator('.notice');
      await expect(notices).toHaveCount(4);
      await expect(dark.locator('.notice-error')).toHaveAttribute('role', 'alert');
      await expect(dark.locator('.notice-info')).toHaveAttribute('role', 'status');
      expect(await rgb(dark.locator('.notice-error'), 'color')).toBe('rgb(254, 202, 202)');
      expect(await rgb(page.getByTestId('cream').locator('.notice-error'), 'color')).toBe('rgb(185, 28, 28)');

      await expect(dark.getByTestId('icons').locator('svg')).toHaveCount(4);

      const buttons = dark.getByTestId('buttons').locator('.algo-btn');
      await expect(buttons).toHaveCount(7);
      expect(await rgb(dark.locator('.algo-btn-danger'), 'color')).toBe('rgb(248, 113, 113)');
      expect(await rgb(dark.locator('.algo-btn-sky'), 'color')).toBe('rgb(125, 211, 252)');
      expect(await rgb(dark.locator('.algo-btn-primary'), 'backgroundColor')).toBe('rgb(251, 191, 36)');

      expect(await rgb(dark.getByTestId('pos'), 'color')).toBe('rgb(74, 222, 128)');
      expect(await rgb(dark.getByTestId('neg'), 'color')).toBe('rgb(248, 113, 113)');
      expect(await rgb(dark.getByTestId('tabular'), 'fontVariantNumeric')).toContain('tabular-nums');
    });

    test('Switch is a role=switch checkbox and toggles', async ({ page }) => {
      await open(page, width);
      const sw = page.getByTestId('dark').getByTestId('switches').getByRole('switch', { name: 'Alpha' });
      await expect(sw).not.toBeChecked();
      await sw.check({ force: true });
      await expect(sw).toBeChecked();
      await expect(sw).toHaveAttribute('aria-checked', 'true');
      await sw.uncheck({ force: true });
      await expect(sw).not.toBeChecked();
      await expect(page.getByRole('switch', { name: 'Disabled switch' }).first()).toBeDisabled();
    });

    test('ModalShell size prop: token width, viewport-safe; Esc closes', async ({ page }) => {
      await open(page, width);
      const expected = { sm: 352, md: 512, lg: 768 };
      for (const s of ['sm', 'md', 'lg', 'full']) {
        await page.getByTestId(`open-${s}`).click();
        const panel = page.getByTestId('modal-panel');
        await expect(panel).toBeVisible();
        const box = await panel.boundingBox();
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(width + 0.5);
        if (s !== 'full') expect(box.width).toBeCloseTo(Math.min(expected[s], width - 24, width - 16), 0);
        else expect(box.width).toBeCloseTo(width - 24, 0);
        // backdrop uses the shared overlay token (rgba(8,12,20,0.72))
        expect(await page.locator('.ms-overlay').evaluate((el) => getComputedStyle(el).backgroundColor))
          .toBe('rgba(8, 12, 20, 0.72)');
        await page.keyboard.press('Escape');
        await expect(panel).toHaveCount(0);
      }
    });
  });
}

test('tokens exist on :root', async ({ page }) => {
  await open(page, 375);
  const t = await page.evaluate(() => {
    const cs = getComputedStyle(document.documentElement);
    const g = (n) => cs.getPropertyValue(n).trim();
    return {
      sky: g('--c-sky'), info: g('--c-info'), backdrop: g('--overlay-backdrop'),
      zb: g('--z-banner'), zf: g('--z-card-fullscreen'), zft: g('--z-card-fullscreen-top'),
      sp1: g('--sp-1'), sp6: g('--sp-6'), gold: g('--cream-gold'), stop: g('--card-stop-mid'),
    };
  });
  expect(t.sky).toBe('#7dd3fc');
  expect(t.info).toBe('#22d3ee');
  expect(t.backdrop).toBe('rgba(8, 12, 20, 0.72)');
  expect([t.zb, t.zf, t.zft]).toEqual(['250', '9998', '9999']);
  expect([t.sp1, t.sp6]).toEqual(['0.2rem', '1rem']);
  expect(t.gold).toBe('#c8a84b');
  expect(t.stop).toBe('#1d2a44');
});
