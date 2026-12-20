/**
 * order_log_text_color.spec.js
 *
 * The order log message text takes its colour from the row level, as the
 * other log tabs do. A fixed off-white on .log-row-msg made it differ.
 *
 * Source-level check: reads the component file directly, so it needs no
 * backend or browser session.
 */
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';

const __dir = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(__dir, '../src/lib/LogPanel.svelte'), 'utf8');

test('order log message text does not override the row level colour', () => {
  // The per-level colour lives on the row (.lp-order-scroll .log-row-<level>).
  // Any rule that targets the message span under the Order tab and sets its
  // own colour would override that level colour, so none may exist.
  const CSS = SRC.replace(/<script[\s\S]*?<\/script>/g, '').replace(/\/\*[\s\S]*?\*\//g, '');
  const msgRules = [...CSS.matchAll(/([^{};`]*log-row-msg[^{};`]*)\{([^}]*)\}/g)]
    .filter((m) => /\.lp-order-scroll\b/.test(m[1]));
  for (const [, selector, body] of msgRules) {
    expect(body, `rule "${selector.trim()}" must not set colour`).not.toMatch(/(^|[;\s])color\s*:/);
  }
  // Level colour rules must still exist on the row, so the level stays visible.
  for (const level of ['ok', 'info', 'warn', 'error', 'debug']) {
    expect(SRC).toMatch(new RegExp(`\\.lp-order-scroll \\.log-row-${level}\\s*\\{\\s*color\\s*:`));
  }
});
