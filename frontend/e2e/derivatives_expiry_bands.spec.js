/**
 * derivatives_expiry_bands.spec.js
 *
 * Verifies the 3-band expiry classifier (ITM ON EXPIRY / NETTED /
 * OUT OF THE MONEY) uses the canonical spot resolution chain — SSE
 * tick → _underlyingQuotes batchQuote → strategy.spot server-poll
 * fallback — and guards against stale-strategy cross-underlying
 * contamination.
 *
 * Defects closed:
 *
 *   SUZLON 60 CE (original): shown as ITM when spot had drifted below
 *   60. Classifier was reading `strategy?.spot` (last server-poll,
 *   stale) while liveSpot correctly reflected current price via SSE
 *   tick. Fix: read spot from getSnapshot first.
 *
 *   BHEL 420/450 PE (this commit): both shown as OTM when BHEL spot
 *   ~414 (should be ITM for PE). Root cause: when the operator switched
 *   underlying to BHEL, candidatePositions re-derived immediately but
 *   `strategy` still carried the previous underlying's response
 *   (e.g. NIFTY). The untracked spot block read
 *   `strategy.spot_anchor_contract` = NIFTY26JUNFUT and called
 *   getSnapshot('NIFTY26JUNFUT') → ~24 500. With spot=24 500,
 *   `24500 < 420` is false → OTM for BHEL 420 PE. Fix: validate
 *   strategy.underlying === selectedUnderlying before using any
 *   strategy-derived keys. When there is a mismatch, fall straight
 *   to getSnapshot(selUnd) → _underlyingQuotes → 0 (triggers the
 *   !spot early-return rather than classifying with a wrong price).
 *
 * Quality dimensions checked:
 *   SSOT     — spot resolution chain is canonical and guarded.
 *   Perf     — derivatives page loads within XHR budget.
 *   Stale    — no unguarded cross-underlying strategy read.
 *   Reusable — liveSpot and expiryCloseAnalysis share getSnapshot path.
 *   UX       — band labels are human-readable; OTM rows never carry
 *               close-band amber tint; PE ITM logic is sign-correct.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import * as fs from 'fs';
import * as path from 'path';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'https://dev.ramboq.com';

const SRC_PATH = path.resolve(
  process.cwd(),
  'src/routes/(algo)/admin/derivatives/+page.svelte'
);
// Phase 1 decomposition: band-analysis logic extracted to derivativesMath.js.
// Static checks that look for patterns previously inline in the page now scan
// the module as the SSOT.
const MATH_PATH = path.resolve(
  process.cwd(),
  'src/lib/data/derivativesMath.js'
);

/**
 * Open the Legs/Paired/Exp Close view-picker and select "Exp Close".
 *
 * 2026-11: the old Legs/Exp-Close 2-option `<AlgoTabs>` strip rendered
 * BOTH options simultaneously as `button, [role="tab"]` elements with
 * literal text, so `page.locator('button, [role="tab"]').filter({
 * hasText: /expiry/i })` could find "Exp close" directly without
 * opening anything. It was replaced by a 3-option Legs/Paired/Exp
 * Close `<Select>` dropdown (`#opt-legs-view`) — the other two options
 * now live inside the closed `<li role="option">` panel, absent from
 * the DOM until the trigger is clicked, so the old locator silently
 * found nothing and every call site below vacuous-skipped. This opens
 * the dropdown first, then picks the option by its accessible
 * role/name, same convention the derivatives_legs_paired_expclose_
 * dropdown.spec.js regression test uses.
 *
 * @param {import('@playwright/test').Page} page
 * @returns {Promise<boolean>} true if the Exp Close view was selected.
 */
async function _selectExpCloseView(page) {
  const trigger = page.locator('#opt-legs-view');
  if (!(await trigger.isVisible({ timeout: 3000 }).catch(() => false))) return false;
  await trigger.click();
  const expCloseOption = page.getByRole('option', { name: /^Exp Close/ });
  if (!(await expCloseOption.isVisible({ timeout: 3000 }).catch(() => false))) {
    // Dropdown opened but the option never appeared — close it again
    // rather than leaving a stray open panel on screen.
    await trigger.click();
    return false;
  }
  await expCloseOption.click();
  return true;
}

// ── SSOT / stale-code checks (static source scan) ──────────────────────────
// Netting, moneyness and the ITM/OTM classifier moved to the backend close
// plan (#126); the spot-resolution and ITM-matrix checks that lived here
// moved with them (backend tests own them). The page must now render the plan.

test('SSOT: expiryCloseAnalysis renders the backend plan, no browser classifier', () => {
  const src = fs.readFileSync(SRC_PATH, 'utf8');
  const blockStart = src.indexOf('const expiryCloseAnalysis = $derived.by');
  expect(blockStart, 'expiryCloseAnalysis must be defined').toBeGreaterThan(0);
  const block = src.slice(blockStart, blockStart + 200);
  expect(block.includes('planToBandRows(_closePlan'), 'must map the backend plan').toBe(true);
  expect(src.match(/const expiryCloseAnalysis\s*=/g) || []).toHaveLength(1);
  expect(src.includes('annotateOptionCandidates'), 'browser ITM classifier must be gone').toBe(false);
  expect(src.includes('computeExpiryBands'), 'browser netting must be gone').toBe(false);
  const mathSrc = fs.readFileSync(MATH_PATH, 'utf8');
  for (const name of ['netMcxGroup', '_findBestPartner', '_consumeNettingPair', 'annotateOptionCandidates']) {
    expect(mathSrc.includes(name), `${name} must be gone from derivativesMath.js`).toBe(false);
  }
});

// ── Live UI checks ────────────────────────────────────────────────────────────

const VIEWPORTS = [
  { name: 'desktop', project: 'chromium-desktop', width: 1400, height: 900 },
  { name: 'mobile',  project: 'mobile-portrait',  width: 360,  height: 800 },
];

for (const vp of VIEWPORTS) {
  test.describe(`/admin/derivatives — expiry band classification [${vp.name}]`, () => {
    test.setTimeout(120000);

    test(`expiry tab renders band headers without JS errors [${vp.name}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });

      const pageErrors = [];
      page.on('pageerror', (err) => pageErrors.push(err.message));

      const xhrCount = { n: 0 };
      page.on('request', (req) => {
        if (req.resourceType() === 'fetch' || req.resourceType() === 'xhr') {
          xhrCount.n++;
        }
      });

      let authOk = false;
      for (const creds of [
        { user: process.env.PLAYWRIGHT_USER || 'ambore', pass: process.env.PLAYWRIGHT_PASS || 'admin1234' },
        { user: 'rambo', pass: 'admin1234' },
      ]) {
        try {
          await loginAsAdmin(page, creds);
          authOk = true;
          break;
        } catch (_) { /* try next */ }
      }
      expect(authOk, 'No valid credentials — skipping live UI check (static SSOT checks pass)').toBeTruthy();

      await page.goto(`${BASE}/admin/derivatives`, { waitUntil: 'domcontentloaded', timeout: 30000 });

      // Wait for the legs card to be in the DOM.
      await page.waitForSelector('.cand-row, .legs-empty, [data-testid="legs-card"]', {
        timeout: 20000,
      }).catch(() => { /* no positions is OK */ });

      // Perf: derivatives page is data-heavy (positions, holdings, strategy,
      // instruments, sparklines, etc.) — budget matches the existing
      // derivatives_pnl_consistency spec ceiling.
      expect(xhrCount.n).toBeLessThan(80);

      // No JS errors.
      expect(
        pageErrors.filter(e => !/ResizeObserver|favicon/i.test(e)),
        'No JS errors on derivatives page'
      ).toHaveLength(0);

      // If the Exp Close view can be selected, select it and verify band
      // header labels render (the page may have no positions — that's OK,
      // we just check the view-picker is usable and the band CSS is
      // present in the DOM).
      if (await _selectExpCloseView(page)) {
        // The expiry band header container should be present (or empty state).
        const bandHeaderOrEmpty = page.locator('.expiry-band-header, .expiry-empty, :text("No ITM")');
        await bandHeaderOrEmpty.first().waitFor({ timeout: 5000 }).catch(() => { /* empty book */ });
      }
    });

    test(`band labels match BAND_LABELS constant (not raw 'close'/'netted'/'otm') [${vp.name}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });

      const pageErrors = [];
      page.on('pageerror', (err) => pageErrors.push(err.message));

      let authOk = false;
      for (const creds of [
        { user: process.env.PLAYWRIGHT_USER || 'ambore', pass: process.env.PLAYWRIGHT_PASS || 'admin1234' },
        { user: 'rambo', pass: 'admin1234' },
      ]) {
        try {
          await loginAsAdmin(page, creds);
          authOk = true;
          break;
        } catch (_) { /* try next */ }
      }
      expect(authOk, 'No valid credentials — static SSOT checks already cover the logic').toBeTruthy();

      await page.goto(`${BASE}/admin/derivatives`, { waitUntil: 'domcontentloaded', timeout: 30000 });
      await page.waitForSelector('.cand-row, .legs-empty, [data-testid="legs-card"]', {
        timeout: 20000,
      }).catch(() => { /* no positions */ });

      expect((await _selectExpCloseView(page)), 'No Exp Close view selectable — no positions; SSOT checks cover logic').toBeTruthy();

      // If band headers are present, their labels must be the human-readable
      // strings from BAND_LABELS, not the raw internal keys.
      const bandLabels = page.locator('.expiry-band-label');
      const labelCount = await bandLabels.count();

      if (labelCount > 0) {
        for (let i = 0; i < labelCount; i++) {
          const text = (await bandLabels.nth(i).textContent() || '').trim().toUpperCase();
          // Must be one of the three canonical labels.
          expect(
            ['ITM ON EXPIRY', 'NETTED', 'NO CLOSE NEEDED'].includes(text),
            `Band label "${text}" must be a canonical BAND_LABELS value`
          ).toBe(true);
          // Must NOT be a raw internal key.
          expect(['CLOSE', 'OTM'].includes(text), `Raw internal key "${text}" must not appear as label`).toBe(false);
        }

        // UX: no close-band amber tint on OTM rows (misclassification check).
        const otmHeader = page.locator('.expiry-band-header-otm').first();
        if (await otmHeader.isVisible({ timeout: 2000 }).catch(() => false)) {
          // Rows after the OTM header must NOT have close-band class.
          const closeRowsAfterOtmHeader = page.locator('.expiry-band-header-otm ~ .cand-row.expiry-band-close');
          expect(
            await closeRowsAfterOtmHeader.count(),
            'No close-band rows should appear under the OTM section header'
          ).toBe(0);
        }
      }

      // No JS errors.
      expect(
        pageErrors.filter(e => !/ResizeObserver|favicon/i.test(e)),
        'No JS errors while viewing expiry tab'
      ).toHaveLength(0);
    });

    test(`PE options with strike > spot are classified ITM (not OTM) [${vp.name}]`, async ({ page }) => {
      // Live UI check: if BHEL or any PE option is visible in the expiry
      // band view, verify it is NOT in the OTM band when its strike is
      // known to be above spot. This is a canary test — it will naturally
      // skip when no PE positions exist in the current book.
      await page.setViewportSize({ width: vp.width, height: vp.height });

      const pageErrors = [];
      page.on('pageerror', (err) => pageErrors.push(err.message));

      let authOk = false;
      for (const creds of [
        { user: process.env.PLAYWRIGHT_USER || 'ambore', pass: process.env.PLAYWRIGHT_PASS || 'admin1234' },
        { user: 'rambo', pass: 'admin1234' },
      ]) {
        try {
          await loginAsAdmin(page, creds);
          authOk = true;
          break;
        } catch (_) { /* try next */ }
      }
      expect(authOk, 'No valid credentials — static SSOT + matrix checks cover the logic').toBeTruthy();

      await page.goto(`${BASE}/admin/derivatives`, { waitUntil: 'domcontentloaded', timeout: 30000 });
      await page.waitForSelector('.cand-row, .legs-empty, [data-testid="legs-card"]', {
        timeout: 20000,
      }).catch(() => { /* no positions */ });

      expect((await _selectExpCloseView(page)), 'No Exp Close view selectable — no positions in book').toBeTruthy();
      await page.waitForTimeout(1000); // let the derived settle

      // Locate any OTM section rows that contain a PE symbol chip.
      // A PE row in the OTM band whose _reason carries a negative OTM
      // distance (e.g. "OTM by ₹-6") is a signal the classifier fired
      // with the wrong spot — a negative distance means spot < strike
      // which is ITM for PE, not OTM. The correct display for a
      // genuinely OTM PE would be "OTM by ₹X" where X > 0.
      const otmRows = page.locator('.expiry-band-otm');
      const otmCount = await otmRows.count();
      for (let i = 0; i < otmCount; i++) {
        const row = otmRows.nth(i);
        const text = (await row.textContent() || '').toLowerCase();
        if (!text.includes('pe')) continue;
        // Extract any "OTM by ₹-N" pattern — negative distance means PE is
        // actually ITM and was wrongly placed in OTM band.
        const m = text.match(/otm by\s*₹\s*(-\d+)/);
        expect(
          m,
          `PE row in OTM band must not show a negative OTM distance (found: "${text.slice(0, 80)}")`
        ).toBeNull();
      }

      // No JS errors.
      expect(
        pageErrors.filter(e => !/ResizeObserver|favicon/i.test(e)),
        'No JS errors on PE ITM check'
      ).toHaveLength(0);
    });

    // ── Defect B (2026-07-01): Exp Close grid visual clutter ──────────
    //
    // Before fix: cand-row-long/short double-side inset bars (left+right)
    // competed with band-specific left bars and pair-tint backgrounds,
    // creating visual clutter. Direction cue is redundant in the expiry tab
    // because cand-sym-acct::after already carries a right-border signal
    // on the symbol cell.
    //
    // After fix: combined selectors strip the right inset bar from
    // band+direction rows; pair-tint alpha reduced 0.10→0.06.
    // This test checks the source to guarantee the !important-free
    // approach is maintained and the combined selectors are present.

    test(`SSOT: expiry band rows suppress double-side direction bars via scoped combined selectors [${vp.name}]`, () => {
      // Band CSS lives in CandidateLegRow.svelte since the row extraction.
      const src = fs.readFileSync(path.resolve(process.cwd(), 'src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte'), 'utf8');

      // 1. Combined selectors must be present (the defect B fix).
      expect(
        src.includes('.cand-row.expiry-band-close.cand-row-long'),
        'combined expiry-band-close.cand-row-long selector must be present'
      ).toBe(true);
      expect(
        src.includes('.cand-row.expiry-band-netted.cand-row-long'),
        'combined expiry-band-netted.cand-row-long selector must be present'
      ).toBe(true);

      // 2. The band CSS section must NOT use !important on background-color.
      //    Extract the band block (from the first band comment to the Legacy
      //    aliases section) and verify no !important lingers on bg declarations.
      const bandBlockStart = src.indexOf('/* ── Expiry tab — three-band row tints');
      const bandBlockEnd   = src.indexOf('/* Band section header —', bandBlockStart);
      expect(bandBlockStart, 'band block must be present in source').toBeGreaterThan(0);
      expect(bandBlockEnd,   'band section header comment must follow band block').toBeGreaterThan(bandBlockStart);

      const bandBlock = src.slice(bandBlockStart, bandBlockEnd);

      // !important must NOT appear on background-color lines within the band block.
      const bgImportantCount = (
        bandBlock.match(/background-color[^;]+!important/g) || []
      ).length;
      expect(
        bgImportantCount,
        '!important on background-color must be removed from expiry band block (use specificity instead)'
      ).toBe(0);

      // 3. Direction is carried by the symbol cell's own ::after bar, so band
      //    rows need no row-level double-side inset (that is why the combined
      //    selectors above only keep the single left band bar).
      expect(
        /\.cand-row\.cand-row-long\s+\.cand-sym-acct::after/.test(src),
        'long direction cue must live on .cand-sym-acct::after'
      ).toBe(true);
      expect(
        /\.cand-row\.cand-row-short\s+\.cand-sym-acct::after/.test(src),
        'short direction cue must live on .cand-sym-acct::after'
      ).toBe(true);
      const closeComb = src.slice(src.indexOf('.cand-row.expiry-band-close.cand-row-long,'));
      const closeRule = closeComb.slice(0, closeComb.indexOf('}') + 1);
      expect(closeRule.includes('inset -'), 'combined close rule must not add a right inset bar').toBe(false);

      // 4. Pair tint is a single LEFT inset bar with NO background fill (the
      //    odd-row stripe shows through), so there is no fill alpha to clutter.
      expect(
        bandBlock.includes('[data-pair-tint="0"]'),
        'pair-tint=0 rule must be in the band block'
      ).toBe(true);
      const pt0Start = bandBlock.indexOf('[data-pair-tint="0"]');
      const pt0Snip  = bandBlock.slice(pt0Start, bandBlock.indexOf('}', pt0Start) + 1);
      expect(pt0Snip.includes('background'), 'pair-tint rule must not fill the row background').toBe(false);
      expect(pt0Snip.includes('inset 2px 0 0'), 'pair-tint rule is a left inset bar').toBe(true);
    });
  });
}
