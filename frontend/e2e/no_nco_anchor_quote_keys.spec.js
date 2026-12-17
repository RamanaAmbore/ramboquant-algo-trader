/**
 * no_nco_anchor_quote_keys.spec.js
 *
 * Regression for the Payoff/NavStrip stale-price flicker: NCO shares
 * tradingsymbols with MCX (GOLD27FEBFUT) but NCO quotes are dead. No
 * /api/quote/batch request may ask for an `NCO:GOLD*` / `NCO:SILVER*` key.
 * Passes only on a build containing the anchorQuoteKey fix.
 * Source-structure test below runs without a deployed build.
 */
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import { loginAsAdmin } from './fixtures/auth.js';

test('source: anchor quote keys are never built from a borrowed exchange', () => {
  const ps = fs.readFileSync('src/lib/PositionStrip.svelte', 'utf8');
  expect(ps).not.toMatch(/`\$\{resolved\.exchange\}:\$\{anchor\}`/);
  // Anchor keys come from the shared builder, which uses anchorQuoteKey().
  expect(ps).toContain('buildUnderlyingSpotPairs(');
  expect(fs.readFileSync('src/lib/data/resolveUnderlying.js', 'utf8')).toContain('anchorQuoteKey(');
  const pl = fs.readFileSync('src/lib/data/pulseLoad.js', 'utf8');
  expect(pl).not.toMatch(/`\$\{info\.exchange\}:\$\{realAnchor\}`/);
});

test('dashboard batch quotes never request NCO:GOLD/SILVER keys', async ({ page }) => {
  const bodies = [];
  page.on('request', (req) => {
    if (req.url().includes('/api/quote/batch')) bodies.push((req.postData() || '') + req.url());
  });
  await loginAsAdmin(page);
  await page.goto('/dashboard');
  await page.waitForTimeout(8000);
  const bad = bodies.filter((b) => /NCO(:|%3A)(GOLD|SILVER|CRUDE|COPPER)/i.test(b));
  expect(bad).toEqual([]);
});
