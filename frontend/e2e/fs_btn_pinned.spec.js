// Verifies the fullscreen control stays anchored at the top-right corner:
//   default mode: the expand (FullscreenButton) control is the card's
//     top-right control, flush with the card's right edge
//   fullscreen mode: the card is position:fixed (z-index above 9999) and the
//     restore control (DefaultSizeButton) is pinned to its top-right
//
// The dashboard Portfolio card (P&L / Capital / Equity) mounts CardControls
// with hideFullscreen=true by design, so it carries no expand control. The
// anchoring is therefore checked on /pulse, whose first card exposes it.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

test('card: fullscreen control sits at top-right (default + fullscreen)', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockPulseEnv(page);
  await mockDerivativesApi(page);
  await loginAsAdmin(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

  // Default mode — the expand control of the first exposing card.
  const expandBtn = page.getByRole('button', { name: /^Expand .+ to fullscreen$/ }).first();
  await expect(expandBtn).toBeVisible({ timeout: 20_000 });

  const distFromCardRight = await expandBtn.evaluate((el) => {
    const btn = el.getBoundingClientRect();
    // Walk up to the enclosing card (the first ancestor at least 300px wide).
    let card = el.parentElement;
    while (card && card.getBoundingClientRect().width < 300) card = card.parentElement;
    const c = card.getBoundingClientRect();
    return (c.x + c.width) - (btn.x + btn.width);
  });
  expect(distFromCardRight, 'expand control flush with its card right edge').toBeLessThan(40);

  // Fullscreen mode — the card is fixed, with the restore control at its top-right.
  await expandBtn.click();
  const card = page.locator('.fs-card-on').first();
  await expect(card).toBeVisible();
  // The fixed layer is the fullscreen card itself (.fs-card-on); the restore
  // control (DefaultSizeButton, class default-btn) is pinned to its top-right.
  const cardStyle = await card.evaluate((el) => {
    const s = getComputedStyle(el);
    return { position: s.position, zIndex: s.zIndex };
  });
  expect(cardStyle.position).toBe('fixed');
  // Equal to the SSOT token --z-card-fullscreen-top (app.css), not a literal.
  const tokenZ = await page.evaluate(() =>
    getComputedStyle(document.documentElement).getPropertyValue('--z-card-fullscreen-top').trim());
  expect(cardStyle.zIndex).toBe(tokenZ);

  const restoreBtn = card.locator('.default-btn').first();
  await expect(restoreBtn).toBeVisible();
  const cardBox = await card.boundingBox();
  const box = await restoreBtn.boundingBox();
  expect(box.y - cardBox.y, 'restore control near the top of the fullscreen card').toBeLessThan(80);
  expect((cardBox.x + cardBox.width) - (box.x + box.width), 'restore control near the right of the fullscreen card').toBeLessThan(80);

  await page.keyboard.press('Escape');
});
