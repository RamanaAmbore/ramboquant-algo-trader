/**
 * Mode-pill computed colours.
 *
 * Five modes — sim / paper / live / replay / shadow — each carry
 * their own pill colour shipped via :global() rules in
 * frontend/src/lib/LogPanel.svelte. Mounting LogPanel anywhere on
 * the page exposes the rules; the /console route does this.
 *
 * Test injects one span per mode into the document and asserts the
 * computed `color` matches the spec.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 20_000;

// Current shipped contract: frontend/src/app.css `.mode-pill-*` rules, which
// resolve to the algo palette tokens (--algo-sky / --algo-orange / --c-long /
// --c-short). SIM and REPLAY share the green long token; LIVE uses the short
// (red) token; SHADOW is orange. These mirror app.css exactly.
const EXPECTED = {
  sim:    'rgb(74, 222, 128)',  // --c-long  #4ade80
  paper:  'rgb(125, 211, 252)', // --algo-sky #7dd3fc
  live:   'rgb(248, 113, 113)', // --c-short #f87171
  replay: 'rgb(74, 222, 128)',  // --c-long  #4ade80
  shadow: 'rgb(251, 146, 60)',  // --algo-orange #fb923c
};

test.describe('Mode-pill computed colours', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  test('every mode pill renders its expected colour', async ({ page }) => {
    // The .mode-pill-* rules are global (app.css), so any algo page that
    // loads the shared stylesheet exposes them. Dashboard is the stable
    // landing page for an admin session.
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    // Inject one span per mode into the body so we can read the
    // computed colour directly.
    await page.evaluate((modes) => {
      const host = document.createElement('div');
      host.id = '__mode_pill_test__';
      host.style.position = 'fixed';
      host.style.left = '-9999px';
      for (const m of modes) {
        const span = document.createElement('span');
        span.className = `mode-pill mode-pill-${m}`;
        span.textContent = m.toUpperCase();
        span.dataset.mode = m;
        host.appendChild(span);
      }
      document.body.appendChild(host);
    }, Object.keys(EXPECTED));

    // Poll until app.css has applied (Vite injects styles after first paint),
    // then read every computed colour in one pass.
    const readAll = () => page.evaluate((modes) => {
      /** @type {Record<string, string>} */
      const out = {};
      for (const m of modes) {
        const el = document.querySelector(`#__mode_pill_test__ [data-mode="${m}"]`);
        out[m] = el ? getComputedStyle(el).color : '';
      }
      return out;
    }, Object.keys(EXPECTED));

    await expect.poll(async () => (await readAll()).sim, { timeout: TIMEOUT }).toBe(EXPECTED.sim);
    const got = await readAll();
    for (const [mode, expectedRgb] of Object.entries(EXPECTED)) {
      expect(got[mode], `mode=${mode} got=${got[mode]}`).toBe(expectedRgb);
    }
  });
});
