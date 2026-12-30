/**
 * navbreakdown_expiry_fallback_marker.spec.js
 *
 * Verifies the 2026-12-14 fix: NavBreakdown's P-slot Expiry P&L column
 * visibly marks a row whose value came from the raw-pnl fallback
 * (`resolveExpiryPnlForAccount`'s `isFallback: true`) instead of the
 * authoritative lognormal projection (`expiryByAcct` prop) — the same
 * substitution-risk class already flagged (but left unmarked) for
 * `baselineGapDayPnlSubstitute`.
 *
 * Source-grep style (no browser/page needed) — matches the established
 * convention already used by navbreakdown_daypnl_ssot.spec.js for this
 * same component, since NavBreakdown.svelte is not independently
 * importable under Vitest (no svelte-compiler plugin registered there).
 *
 * Run:
 *   PLAYWRIGHT_SKIP_WEBSERVER=1 npx playwright test \
 *     e2e/navbreakdown_expiry_fallback_marker.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';

const REPO = new URL('../../', import.meta.url).pathname.replace(/\/$/, '');

const NAV_BREAKDOWN_PATH =
  REPO + '/frontend/src/lib/NavBreakdown.svelte';
const NAV_JS_PATH =
  REPO + '/frontend/src/lib/data/nav.js';

test.describe('NavBreakdown Expiry P&L fallback marker (2026-12-14)', () => {
  test('nav.js exports a pure resolveExpiryPnlForAccount helper that returns {value, isFallback}', () => {
    const source = readFileSync(NAV_JS_PATH, 'utf-8');
    expect(source).toMatch(/export function resolveExpiryPnlForAccount\(/);
    // Authoritative source wins when present, even a real 0.
    expect(source).toMatch(/if \(expiryByAcct\?\.has\(acct\)\)\s*\{/);
    // Fallback source is used, and flagged, only when the authoritative
    // source has no entry for this account.
    expect(source).toMatch(/if \(fallbackByAcct\?\.has\(acct\)\)\s*\{/);
  });

  test('NavBreakdown imports resolveExpiryPnlForAccount and uses it to build _pByAcct.expiryIsFallback', () => {
    const source = readFileSync(NAV_BREAKDOWN_PATH, 'utf-8');
    expect(source).toMatch(
      /import \{[^}]*\bresolveExpiryPnlForAccount\b[^}]*\} from '\$lib\/data\/nav\.js';/
    );
    const pByAcctStart = source.indexOf('const _pByAcct');
    const pByAcctEnd = source.indexOf('});', pByAcctStart);
    const pByAcctBlock = source.slice(pByAcctStart, pByAcctEnd);
    expect(pByAcctBlock).toMatch(
      /resolveExpiryPnlForAccount\(acct, expiryByAcct, _expiryFallback\)/
    );
    expect(pByAcctBlock).toMatch(/expiryIsFallback/);
    // The old unconditional substitution (no flag captured at all) is gone.
    expect(pByAcctBlock).not.toMatch(
      /const expiryPnl\s*=\s*expiryByAcct\.get\(acct\)\s*\?\?\s*_expiryFallback\.get\(acct\)\s*\?\?\s*null;/
    );
  });

  test('_pTotal.expiryIsFallback is true whenever ANY contributing account used the fallback', () => {
    const source = readFileSync(NAV_BREAKDOWN_PATH, 'utf-8');
    const pTotalStart = source.indexOf('const _pTotal');
    const pTotalEnd = source.indexOf('}));', pTotalStart);
    const pTotalBlock = source.slice(pTotalStart, pTotalEnd + 4);
    expect(pTotalBlock).toMatch(
      /expiryIsFallback:\s*_pByAcct\.some\(r => r\.expiryIsFallback\)/
    );
  });

  test('the expiry column valueFormatter appends a trailing * only when expiryIsFallback is true, and never mutates the numeric cell value', () => {
    const source = readFileSync(NAV_BREAKDOWN_PATH, 'utf-8');
    const expiryCol = source.match(/\{\s*field:\s*'expiry'[\s\S]*?headerTooltip:[^}]*\}/)?.[0] ?? '';
    expect(expiryCol, 'expiry column def with headerTooltip not found').not.toBe('');
    // cellClass stays the plain agDirCellText (reads p.value, a number —
    // never the formatted/suffixed string), so sign-based colouring is
    // unaffected by the marker.
    expect(expiryCol).toMatch(/cellClass:\s*agDirCellText/);
    // valueFormatter only appends '*' to the DISPLAY text, after the
    // null -> '—' check (agAggFmt), and only when expiryIsFallback.
    expect(expiryCol).toMatch(/txt !== '—' && p\.data\?\.expiryIsFallback/);
    expect(expiryCol).toMatch(/`\$\{txt\}\*`/);
    // The header tooltip explains what the marker means.
    expect(expiryCol).toMatch(/headerTooltip:.*trailing \* marks/);
  });

  test('the row-data effect threads expiryIsFallback into both rowData and the TOTAL pinned row', () => {
    const source = readFileSync(NAV_BREAKDOWN_PATH, 'utf-8');
    const effectStart = source.indexOf("_pGrid.setGridOption('rowData'");
    const effectEnd = source.indexOf('});', effectStart);
    const effectBlock = source.slice(effectStart, effectEnd);
    expect(effectBlock, 'rowData mapping must include expiryIsFallback').toMatch(
      /expiryIsFallback:\s*r\.expiryIsFallback/
    );
    expect(effectBlock, 'pinnedBottomRowData (TOTAL) must include expiryIsFallback').toMatch(
      /expiryIsFallback:\s*_pTotal\.expiryIsFallback/
    );
  });

  test('the caption explains the * marker, but only when a fallback is actually active this render', () => {
    const source = readFileSync(NAV_BREAKDOWN_PATH, 'utf-8');
    const captionStart = source.indexOf('const _caption');
    const captionEnd = source.indexOf('\n  });', captionStart);
    const captionBlock = source.slice(captionStart, captionEnd);
    expect(captionBlock).toMatch(/_pTotal\.expiryIsFallback/);
    expect(captionBlock).toMatch(/projection unresolved for that account/);
  });

  test('the CSV export is NOT given the * marker — exported value stays a plain number', () => {
    const source = readFileSync(NAV_BREAKDOWN_PATH, 'utf-8');
    // Anchor on the real function DEFINITION, not the bare "_downloadCsv"
    // substring — that substring also appears earlier in the file inside
    // `export function downloadCsv() { _downloadCsv(); }`, which sits
    // BEFORE the caption block in file order. Anchoring there would make
    // the subsequent "if (activeSlot === 'P') {" search land on the
    // CAPTION's own P-branch (which legitimately mentions '*' in its
    // fallback-marker text) instead of the CSV export function's P-branch.
    const fnStart = source.indexOf('function _downloadCsv() {');
    expect(fnStart, '_downloadCsv function definition not found').toBeGreaterThan(-1);
    const csvStart = source.indexOf("if (activeSlot === 'P') {", fnStart);
    const csvEnd = source.indexOf("} else if (activeSlot === 'M')", csvStart);
    const csvBlock = source.slice(csvStart, csvEnd);
    // The Expiry P&L CSV column still formats via the plain `String(v)`
    // rule shared by every other numeric column in this export — no
    // '*' suffix logic was added to the CSV path.
    expect(csvBlock).toMatch(
      /header:\s*(?:'Expiry P&L'|POPUP_LABELS\.expiry),\s*key:\s*'expiryPnl',\s*format:\s*\(v\)\s*=>\s*v == null \? '' : String\(v\)/
    );
    expect(csvBlock).not.toMatch(/\*/);
  });
});
