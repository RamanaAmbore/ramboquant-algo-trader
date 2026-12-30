/**
 * order_ticket_market_badge_and_error_toast.spec.js
 *
 * 2026-10-20 — UX audit fix (parallel to a backend fix for an MCX evening-
 * session market-hours regression). Two frontend gaps covered here:
 *
 * 1. OrderTicket.svelte already computed a correct, holiday-aware `_isOpen`
 *    value (isNseOpen()/isMcxOpen()/isMarketOpen() from $lib/marketHours)
 *    on every depth-quote tick, but nothing rendered it — dead code. Fixed
 *    by surfacing a small per-exchange open/closed badge, reusing the exact
 *    palette convention RefreshButton.svelte already uses for its own
 *    `.rf-mkt-*` classes (open = algo-green, closed = muted slate), plus a
 *    30s visibleInterval re-check (mirrors RefreshButton's `_mktTimer`) so
 *    the badge flips at a session boundary even when depth polling is idle.
 *
 *    Critical placement note: the badge markup is deliberately OUTSIDE the
 *    `{#if !symbolHidden}` gate — SymbolPanel.svelte (the ONLY real caller
 *    of <OrderTicket>, per `grep -rln "<OrderTicket" src`) always passes
 *    `symbolHidden={true}` since it renders its own symbol picker. A badge
 *    gated on `!symbolHidden` would never render on the real embedded
 *    surface operators actually use to place orders.
 *
 *    2026-10-22 redesign (operator: "the market open badge should show
 *    the following values. market open, mcx open and non-mcx open") —
 *    the single symbol-specific pill became three fixed, symbol-agnostic
 *    pills. Same day, later: those three pills moved AGAIN, out of this
 *    modal entirely and into the shared page header
 *    (`AlgoTimestamp.svelte`'s "M"/"MCX"/"Eq" pills) — market status is
 *    page-wide ambient information, not something specific to having an
 *    order ticket open. That coverage now lives in
 *    `algo_timestamp_market_badge.spec.js`; this file keeps only the
 *    OrderTicket-internal computation tests (which still exist — they
 *    feed `_modalNotice` below) and drops the SymbolPanel-pill-specific
 *    assertions. The OLD symbol-specific values (`_mktBadgeOpen`/
 *    `_mktBadgeExchShell`) are NOT dead code — they remain the single
 *    source of truth for `_modalNotice`'s "market closed — order will
 *    queue" warning (see the live-incident fix below), instead of
 *    `_modalNotice` re-deriving its own, buggier exchange resolution.
 *
 * 1b. Live incident fix, same day: an MCX order showed the generic
 *    "Market closed — order will queue" banner while MCX was genuinely
 *    open. Root cause: `_modalNotice` read `_pickedExchange || exchange`
 *    (the raw, UNRESOLVED exchange hint — several callers, e.g.
 *    PageHeaderActions, pass a generic 'NSE' hint for a blank ticket)
 *    plus a narrow tradingsymbol-pattern regex that never matched a bare
 *    commodity root ("GOLD", "CRUDEOIL" with no FUT/CE/PE suffix — the
 *    normal shape before a contract is picked, and the Chain tab's
 *    permanent shape). Fixed by reading `_mktBadgeOpen`/
 *    `_mktBadgeExchShell` instead — the same resolved values the badge
 *    itself already used, which for Ticket mirror OrderTicket's own
 *    `_resolvedExchange` (instruments-cache lookup, corrects the wrong
 *    'NSE' hint) and for Chain mirror the focused-leg/instrument-cache
 *    resolution. The dead `_MCX_NAMES_RE` regex and its `<script
 *    module>` block were deleted.
 *
 * Amended 2026-11 — duplicated-polling consolidation audit: four
 * components (RefreshButton.svelte, PositionStrip.svelte, OrderTicket.svelte,
 * SymbolPanel.svelte's Chain-tab resolution) each ran their own 30s
 * `visibleInterval` timer re-invoking isNseOpen()/isMcxOpen() independently.
 * Consolidated onto one shared `marketOpenStore` singleton (stores.js,
 * backed by `createMarketOpenPoll()` in marketHours.js) — one poll feeds
 * every subscriber instead of four. OrderTicket.svelte's own
 * `_mktOpenForExchange` per-exchange mapping function, its `_isOpen`
 * `$state`, and `_recomputeMktOpen()` are all UNCHANGED — only what
 * TRIGGERS `_recomputeMktOpen()` on a timer changed, from a bare
 * `visibleInterval(_recomputeMktOpen, 30_000)` call to a
 * `marketOpenStore.subscribe(...)` call. The test below ("re-checks on a
 * 30s visibleInterval") is updated to assert the new mechanism; every
 * other test in this file (the `_mktOpenForExchange` mapping, the toast
 * truncation fix, the live-incident regressions) is untouched by this
 * amendment.
 *
 * 2. The submit-error toast (`toast.error(...)`) truncated the error
 *    string to 80 chars via a bare `.slice(0, 80)` on the SHORT, already
 *    ~32-char-capped `submitErr` (api.js's `_trimDetail`, by design, for
 *    the persistent inline banner — CLAUDE.md: "~25-35 chars so layout
 *    doesn't shift"). A real 409 market-hours rejection (holiday / evening-
 *    session explanation) runs 130+ chars and got cut off mid-sentence
 *    well before even hitting the 80-char slice. Fixed by preferring the
 *    already-existing `submitErrFull` (api.js's untruncated
 *    `err.fullMessage` — the R6 fix's own "callers that have room... can
 *    show the operator what actually happened" mechanism) and raising the
 *    toast's own cap to 200 so a realistic message isn't re-clipped there
 *    either. `Toast.svelte`'s `.rbq-toast-msg` has no `white-space: nowrap`
 *    / `text-overflow: ellipsis` — wraps via `word-break: break-word`, so
 *    a longer string is not visually re-truncated by the toast UI itself.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockTicketEnv, pickSideAndQty, submitUntilSent } from './fixtures/ticketEnv.js';
import { mockChainEnv } from './fixtures/chainEnv.js';
import { readFileSync } from 'fs';

const REPO = new URL('../../', import.meta.url).pathname.replace(/\/$/, '');

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const ROOT = REPO + '/frontend/src/lib';

// Deterministic instrument master: the contracts these tests used to type (NIFTY26OCTFUT,
// CRUDEOIL26NOVFUT) expire, after which the picker has nothing to suggest.
async function _mockInstruments(page) {
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      cycle_date: '2026-12-15', count: 2,
      items: [
        { s: 'NIFTY27JANFUT', e: 'NFO', t: 'FUT', ls: 75, ts: 0.05, u: 'NIFTY', x: '2027-01-26' },
        { s: 'CRUDEOIL27JANFUT', e: 'MCX', t: 'FUT', ls: 100, ts: 1, u: 'CRUDEOIL', x: '2027-01-19' },
      ],
    }),
  }));
}

async function _seedNiftyOnTicket(page) {
  await _mockInstruments(page);
  await page.goto(`${BASE}/orders`, { waitUntil: 'domcontentloaded', timeout: 30000 });
  const symInput = page.locator('.ssi-input').first();
  await expect(symInput).toBeVisible({ timeout: 15_000 });
  await symInput.fill('NIFTY27JANFUT');
  const sugg = page.locator('.ssi-drop .ssi-row').first();
  await expect(sugg).toBeVisible({ timeout: 45_000 });
  await sugg.click({ force: true });
  await page.waitForTimeout(500);
}

test.describe('OrderTicket market-state badge', () => {
  test('source: badge reads the existing _isOpen (no new market-hours math), delegates to the shared segmentOpenForExchange()', () => {
    const orderTicket = readFileSync(`${ROOT}/order/OrderTicket.svelte`, 'utf-8');
    // 2026-12-14 registry consolidation: no longer imports isNseOpen/
    // isMcxOpen directly (those calls now live only inside
    // marketHours.js's own segmentOpenForExchange() — see that file's
    // pinned test in order_ticket_market_badge_and_error_toast.spec.js's
    // other "source:" test above). OrderTicket still has no bespoke
    // re-implementation of market-hours logic; isMarketOpen remains
    // dropped (2026-10-20, 2nd pass) along with the permissive
    // any-segment-open fallback for an unrecognized exchange.
    expect(orderTicket).toContain("import { segmentOpenForExchange } from '$lib/marketHours'");
    expect(orderTicket).not.toMatch(/import\s*\{[^}]*isMarketOpen[^}]*\}\s*from\s*'\$lib\/marketHours'/);
    expect(orderTicket).toMatch(/return segmentOpenForExchange\(exch\);/);
    // 2026-10-21 shared-row re-wire: the badge MARKUP moved to
    // SymbolPanel.svelte (renders for both Ticket and Chain tabs). The
    // computation stays here — OrderTicket publishes it via _ticketState.
    expect(orderTicket).toMatch(/mktOpen:\s*_isOpen/);
    // 2026-10-22, later same day: the visible 3-pill markup moved AGAIN,
    // out of SymbolPanel.svelte entirely and into the shared page header
    // (AlgoTimestamp.svelte) — see algo_timestamp_market_badge.spec.js
    // for that coverage. `ot-market-badge` must no longer exist anywhere
    // in SymbolPanel.svelte.
    const symbolPanel = readFileSync(`${ROOT}/SymbolPanel.svelte`, 'utf-8');
    expect(symbolPanel).not.toContain('data-testid="ot-market-badge"');
    // `_mktBadgeOpen`/`_mktBadgeExchShell` are NOT dead code after the
    // header move — they must still feed `_modalNotice`'s market-closed
    // warning (see the live-incident regression test below). Lock that
    // wiring here so a future edit can't silently drop it without this
    // test failing, which would otherwise look like "cleaning up unused
    // derived values."
    expect(symbolPanel).toMatch(/const _mktBadgeOpen = \$derived/);
    expect(symbolPanel).toMatch(/const _mktBadgeExchShell = \$derived/);
  });

  test('source: badge per-exchange mapping delegates to the shared registry-backed classifier, not a hand-copied branch chain (2026-10-20 fix; 2026-12-14 registry consolidation)', () => {
    // Backend table (agent_engine.py): NSE/BSE/NFO/BFO/CDS/BCD -> equity
    // (isNseOpen), MCX/NCO -> commodity (isMcxOpen). Before the 2026-10-20
    // fix, CDS was wrongly routed through isMcxOpen() and NCO fell
    // through to the generic isMarketOpen() instead of isMcxOpen() --
    // the point of the badge is matching that segment table, so a
    // mismatch here is the exact "two different numbers for the same
    // fact" class of defect the badge exists to prevent.
    //
    // 2026-12-14: `_mktOpenForExchange` no longer hand-copies its own
    // branch chain (that was the actual duplication a later audit
    // flagged, with this very test as the documented reason the
    // duplication was kept — see the superseded comment this replaces).
    // It now delegates to marketHours.js's `segmentOpenForExchange()`,
    // which itself classifies via the generated exchange registry
    // (`$lib/generated/exchanges.json`, mirrored from the backend's
    // canonical `backend/shared/exchanges.py`) instead of a second
    // hardcoded literal chain. This test now pins the DELEGATION, plus
    // the registry's own membership (so a registry drift that silently
    // dropped/misclassified an exchange would still fail this test),
    // rather than a literal `exch === 'CODE'` branch chain.
    const orderTicket = readFileSync(`${ROOT}/order/OrderTicket.svelte`, 'utf-8');
    const fnMatch = orderTicket.match(/function _mktOpenForExchange\([^)]*\)\s*\{[\s\S]*?\n  \}/);
    expect(fnMatch, '_mktOpenForExchange function not found').not.toBeNull();
    const fn = fnMatch[0];

    // Delegates — no independent branch chain of its own anymore.
    expect(fn).toMatch(/return segmentOpenForExchange\(exch\);/);
    expect(fn).not.toMatch(/exch === '[A-Z]+'/);
    expect(orderTicket).toMatch(/import\s*\{[^}]*segmentOpenForExchange[^}]*\}\s*from\s*'\$lib\/marketHours'/);

    // The real classification logic now lives in marketHours.js +
    // exchangeSegment.js — assert it there instead.
    const marketHours = readFileSync(`${ROOT}/marketHours.js`, 'utf-8');
    expect(marketHours).toMatch(/import\s*\{\s*segmentForExchange\s*\}\s*from\s*'\.\/data\/exchangeSegment\.js'/);
    const segFnMatch = marketHours.match(/export function segmentOpenForExchange\([^)]*\)\s*\{[\s\S]*?\n\}/);
    expect(segFnMatch, 'segmentOpenForExchange function not found in marketHours.js').not.toBeNull();
    const segFn = segFnMatch[0];
    expect(segFn).toMatch(/segment === 'commodity'[\s\S]{0,40}isMcxOpen\(\)/);
    expect(segFn).toMatch(/segment === 'equity'[\s\S]{0,40}isNseOpen\(\)/);
    // Unrecognized-exchange fallback must be fail-closed (false), not
    // the old permissive isMarketOpen() any-segment-open check — matches
    // the backend's _segment_for_exchange -> None -> "never wrongly
    // allow" convention (2026-10-20, 2nd pass).
    expect(segFn).toMatch(/return false;\s*\}$/);
    expect(segFn).not.toMatch(/isMarketOpen/);

    // Registry membership itself — the actual facts the old literal
    // chain encoded, now sourced from the generated artifact.
    const exchangesJson = JSON.parse(
      readFileSync(`${ROOT}/generated/exchanges.json`, 'utf-8')
    );
    expect(new Set(exchangesJson.commodity_exchanges)).toEqual(new Set(['MCX', 'NCO']));
    const equitySet = exchangesJson.all_exchanges.filter(
      (ex) => !exchangesJson.commodity_exchanges.includes(ex)
    );
    expect(new Set(equitySet)).toEqual(new Set(['NFO', 'NSE', 'BSE', 'BFO', 'CDS', 'BCD']));
  });

  test('source: badge re-checks via the shared marketOpenStore subscription (not just on depth-quote ticks) — 2026-11 consolidation, was its own bare 30s visibleInterval', () => {
    const orderTicket = readFileSync(`${ROOT}/order/OrderTicket.svelte`, 'utf-8');
    // Subscribes to the shared singleton (stores.js) instead of running
    // its own duplicate 30s visibleInterval timer — RefreshButton.svelte,
    // PositionStrip.svelte and SymbolPanel.svelte's Chain-tab resolution
    // now share this exact same one poll.
    expect(orderTicket).toMatch(/import \{[^}]*marketOpenStore[^}]*\} from '\$lib\/stores'/);
    expect(orderTicket).toMatch(/_mktTimer\s*=\s*marketOpenStore\.subscribe\(\(\)\s*=>\s*_recomputeMktOpen\(\)\)/);
    // The old bare-timer call must be gone — this is the whole point of
    // the consolidation (one poll feeding every subscriber, not four).
    expect(orderTicket).not.toMatch(/visibleInterval\(_recomputeMktOpen,\s*30_000\)/);
    // Timer must be torn down on destroy — same convention as every
    // other interval-owning effect in this file.
    const onDestroyIdx = orderTicket.indexOf('onDestroy(() => {');
    const onDestroyBlock = orderTicket.slice(onDestroyIdx, onDestroyIdx + 400);
    expect(onDestroyBlock).toMatch(/_mktTimer\?\.\(\)/);
  });

  test('live: the shared CHASE/BRACKET/DRAFT row is absent on the Chart tab (2026-10-22 fix)', async ({ page }) => {
    // Operator: "chase, mcx open, draft and brackets are not applicable
    // in chart tab of order modal... remove it in chart tab." Before
    // this fix the row's guard only excluded the CLI tab. The market
    // badge's own absence-on-Chart-tab coverage moved with it to the
    // header (it's now page-wide and visible regardless of tab) — see
    // algo_timestamp_market_badge.spec.js. This test keeps only the
    // structural claim that's still true of THIS component: the
    // CHASE/BRACKET/DRAFT row itself.
    await loginAsAdmin(page);
    await _seedNiftyOnTicket(page);

    await expect(page.locator('.oes-chase-row')).toHaveCount(1);

    const chartTab = page.getByRole('tab', { name: /chart/i }).first();
    expect(!(await chartTab.count() === 0), 'Chart tab not present in this build/account state').toBe(true);
    await chartTab.click();
    await expect(page.locator('.oes-chase-row')).toHaveCount(0);

    // Switching back to Ticket restores the row.
    await page.getByRole('tab', { name: /ticket/i }).first().click();
    await expect(page.locator('.oes-chase-row')).toHaveCount(1);
  });

  test('live incident regression: an unresolved-exchange prop ("NSE" hint, real symbol is MCX) must not show the generic "Market closed" notice while MCX is open (2026-10-22)', async ({ page }) => {
    // Root cause: `_modalNotice` used to read the raw, unresolved
    // `exchange` prop (several callers, e.g. PageHeaderActions, pass a
    // generic 'NSE' hint for a blank ticket) instead of the same
    // resolved value the badge uses. Reproduced via the bookmarkable
    // /orders?symbol=&exchange= URL params (AV slice) with a bare MCX
    // commodity root and NO exchange — mirrors a blank ticket that
    // later resolves to an MCX contract purely from the instruments
    // cache, exactly like the live-reported incident.
    await page.route('**/api/market/status', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        nse_open: false,
        mcx_open: true,
        any_open: true,
        is_holiday: false,
        checked_at: new Date().toISOString(),
      }),
    }));
    await loginAsAdmin(page);
    await mockTicketEnv(page);
    await _mockInstruments(page);
    await page.goto(`${BASE}/orders?symbol=CRUDEOIL`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    // Market-status badge moved to the shared page header
    // (AlgoTimestamp.svelte) same day, later collapsed to a single pill
    // (2026-10-23) — used here only as the "the mock has landed" sync
    // point, not as the thing under test (that's
    // algo_timestamp_market_badge.spec.js's job). mcx_open=true/
    // nse_open=false resolves to the "mcx-only" bucket on the one pill.
    const mktPill = page.locator('[data-testid="algo-ts-market-badge-any"]').first();
    await expect(mktPill).toBeVisible({ timeout: 15_000 });
    await expect(mktPill).toHaveClass(/ats-mkt-mcx-only/, { timeout: 10_000 });

    // Wait for the ticket's OWN bare-root exchange resolution to settle
    // before checking the notice — `/api/instruments` is a large (~90k
    // row) payload; the real instruments-cache warm-up (not this test's
    // network-mocked /api/market/status) is the slow dependency here,
    // empirically observed to take anywhere from ~6s to ~18s over a
    // real proxied dev connection (generous timeout to absorb that
    // variance, matching this file's existing 45s convention for other
    // network-dependent waits). Product flipping to NRML is a real,
    // observable signal that `kind` has resolved CRUDEOIL as a future
    // (not the pre-cache equity-default 'EQ') — i.e. that
    // `_resolvedExchange`/`_exchange` have genuinely settled on MCX,
    // not just that the mocked pill text happens to match by
    // coincidence of the global flags being symbol-agnostic (see the
    // fix above — those two are independent signals, which is exactly
    // why this test checks both).
    const productSel = page.locator('[aria-label="Product"]').first();
    await expect(productSel).toHaveText(/NRML/i, { timeout: 45_000 });

    // The notice banner must NOT show the generic "Market closed" text —
    // either it's absent, or (if some OTHER, unrelated notice is present)
    // it must not be the market-hours one.
    const notice = page.locator('.oes-notice').first();
    if (await notice.count() > 0) {
      const text = (await notice.textContent() || '');
      expect(text).not.toContain('Market closed');
      expect(text).not.toContain('MCX closed');
    }
  });

  test('live incident regression: the Chain tab for a bare MCX root with no leg staged must not show "Market closed" while MCX is open (2026-10-29)', async ({ page }) => {
    // Root cause: unlike Ticket (which mirrors OrderTicket's own
    // `_resolvedExchange`, with a bare-root `findNearestFuture` rescue
    // added 2026-10-22/23), Chain's own `_chainMktExch` had no such
    // rescue — it fell straight to `getInstrument(_ltpSym)`, and when
    // `_ltpSym` is a bare commodity root ("GOLD", the Chain tab's
    // permanent shape before a strike is picked) `getInstrument()` can
    // never hit (a bare root is never a real instrument row), so it
    // fell through to the hardcoded 'NFO' default. With MCX open and
    // NFO closed, that produced the exact reported symptom: the
    // Chain-tab order notice said "Market closed" while MCX was
    // genuinely open. Fixed by re-resolving via `resolveUnderlying()`
    // directly (which already knows MCX commodities default to 'MCX'
    // even on its own stub-fallback branch) instead of re-deriving the
    // same lookup a second, lossy way.
    await page.route('**/api/market/status', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        nse_open: false,
        mcx_open: true,
        any_open: true,
        is_holiday: false,
        checked_at: new Date().toISOString(),
      }),
    }));
    await loginAsAdmin(page);
    // Instrument master (GOLD is an MCX root), chain quotes and ticket envelope.
    await mockChainEnv(page);
    await page.goto(`${BASE}/orders?symbol=GOLD`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const mktPill = page.locator('[data-testid="algo-ts-market-badge-any"]').first();
    await expect(mktPill).toBeVisible({ timeout: 15_000 });
    await expect(mktPill).toHaveClass(/ats-mkt-mcx-only/, { timeout: 10_000 });

    const chainTab = page.getByRole('tab', { name: 'Chain' });
    await expect(chainTab).toBeEnabled({ timeout: 45_000 });
    await chainTab.click();

    // No leg staged — reproduces the bare-root (no CE/PE suffix) shape
    // the bug depended on. Generous timeout absorbs the same real
    // instruments-cache warm-up variance the Ticket-tab test above
    // documents.
    const notice = page.locator('.oes-notice').first();
    await page.waitForTimeout(2000);
    if (await notice.count() > 0) {
      const text = (await notice.textContent() || '');
      expect(text).not.toContain('Market closed');
      expect(text).not.toContain('MCX closed');
    }
  });
});

test.describe('OrderTicket submit-error toast truncation', () => {
  test('source: toast prefers submitErrFull and caps at 200, not the old bare submitErr.slice(0, 80)', () => {
    const orderTicket = readFileSync(`${ROOT}/order/OrderTicket.svelte`, 'utf-8');
    expect(orderTicket).not.toMatch(/toast\.error\(`Order failed[^`]*\$\{submitErr\}`\.slice\(0,\s*80\)/);
    expect(orderTicket).toMatch(/toast\.error\(`Order failed[^`]*\$\{submitErrFull \|\| submitErr\}`\.slice\(0,\s*200\)/);
  });

  test('live: a real 409 market-hours rejection renders its FULL detail in the toast, not truncated (2026-10-20 rewrite)', async ({ page }) => {
    // Replaces the old made-up-string "logic" test, which only exercised
    // String.slice() in Node and never touched the app. This intercepts
    // the real /api/orders/ticket submit call and reads the actual
    // rendered .rbq-toast-msg element — the strongest guard for this
    // class of bug (same pattern as
    // order_ticket_template_toggle_regression.spec.js's request-
    // interception test).
    //
    // Detail text mirrors the EXACT wording
    // backend/api/routes/orders_place.py:_ticket_closed_market_detail()
    // produces for an MCX evening-session rejection (134 chars, > the
    // task's 130-char floor and well past the OLD 80-char toast cap).
    const detail =
      "Exchange MCX is closed. Orders for CRUDEOIL26NOVFUT can only be " +
      "placed during MCX's market hours, or its evening session on a holiday.";
    expect(detail.length).toBeGreaterThan(130);

    await page.route('**/api/admin/execution/mode', async (route) => {
      if (route.request().method() === 'GET') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ mode: 'paper', branch: 'dev', allowed_modes: ['idle', 'sim', 'replay', 'paper', 'shadow'] }),
        });
      } else {
        await route.continue();
      }
    });
    await page.route('**/api/orders/ticket', async (route) => {
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({ detail }),
      });
    });

    await loginAsAdmin(page);
    // Deterministic account + depth + preflight envelope (a routable default
    // account, so the submit is not refused with "Pick an account").
    await mockTicketEnv(page);
    await _mockInstruments(page);
    await page.goto(`${BASE}/orders`, { waitUntil: 'domcontentloaded', timeout: 30000 });
    const symInput = page.locator('.ssi-input').first();
    await expect(symInput).toBeVisible({ timeout: 15_000 });
    await symInput.fill('CRUDEOIL27JANFUT');
    const sugg = page.locator('.ssi-drop .ssi-row').first();
    await expect(sugg).toBeVisible({ timeout: 45_000 });
    await sugg.click({ force: true });

    // MARKET avoids the "limit price required" validation gate.
    const typeTrigger = page.locator('[aria-label="Order type"]').first();
    await typeTrigger.click();
    const marketOpt = page.locator('.rbq-select-option-label').filter({ hasText: /^MARKET$/ }).first();
    await marketOpt.click();
    await expect(typeTrigger).toContainText('MARKET', { timeout: 5_000 });

    // A real BUY with a real quantity; a disabled submit is a failure of the
    // ticket under test, never a silent skip.
    await pickSideAndQty(page, 'BUY');
    const submitBtn = page.locator('.oes-common-submit, .ot-submit').first();
    await expect(submitBtn).toBeVisible({ timeout: 8_000 });
    await expect(submitBtn, 'submit enabled once the MARKET BUY ticket is complete').toBeEnabled({ timeout: 10_000 });
    // Re-clicks while the cold lot-size guard resolves, and clicks through the
    // LIVE-confirm overlay a closed exchange raises — both before the POST.
    await submitUntilSent(page, submitBtn);

    const toastMsg = page.locator('.rbq-toast-msg').first();
    await expect(toastMsg).toBeVisible({ timeout: 5_000 });
    const text = (await toastMsg.textContent()) || '';
    expect(text).toContain(detail);
    // Regression guard: the OLD 80-char slice on the bare (already-
    // trimmed) submitErr would have cut this well short of the full
    // sentence — confirm the rendered text is NOT the truncated form.
    expect(text.length).toBeGreaterThan(80);
  });

  test('a repeat / wide-spread refusal asks once, above the ticket, then resends with both flags', async ({ page }) => {
    await page.route('**/api/admin/execution/mode', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', branch: 'dev', allowed_modes: ['paper'] }),
    }));
    const sent = /** @type {any[]} */ ([]);
    await page.route('**/api/orders/ticket', async (route) => {
      sent.push(route.request().postDataJSON());
      const confirmed = !!sent[sent.length - 1].confirm_repeat;
      await route.fulfill({
        status: confirmed ? 200 : 409, contentType: 'application/json',
        body: JSON.stringify(confirmed ? { order_id: '1', status: 'OPEN', mode: 'paper' } : {
          detail: 'Confirm before placing.',
          extra: { needs_confirmation: ['repeat', 'spread'],
            lines: ['Repeat order: BUY X already has qty 10 still open.', 'Spread: X: spread too wide.'] },
        }),
      });
    });

    await loginAsAdmin(page);
    // Deterministic account + depth + preflight envelope (a routable default
    // account, so the submit is not refused with "Pick an account").
    await mockTicketEnv(page);
    await _mockInstruments(page);
    await page.goto(`${BASE}/orders`, { waitUntil: 'domcontentloaded', timeout: 30000 });
    const symInput = page.locator('.ssi-input').first();
    await expect(symInput).toBeVisible({ timeout: 15_000 });
    await symInput.fill('CRUDEOIL27JANFUT');
    const sugg = page.locator('.ssi-drop .ssi-row').first();
    await expect(sugg).toBeVisible({ timeout: 45_000 });
    await sugg.click({ force: true });

    // MARKET avoids the "limit price required" validation gate.
    const typeTrigger = page.locator('[aria-label="Order type"]').first();
    await typeTrigger.click();
    const marketOpt = page.locator('.rbq-select-option-label').filter({ hasText: /^MARKET$/ }).first();
    await marketOpt.click();
    await expect(typeTrigger).toContainText('MARKET', { timeout: 5_000 });

    await pickSideAndQty(page, 'BUY');
    const submitBtn = page.locator('.oes-common-submit, .ot-submit').first();
    await expect(submitBtn).toBeEnabled({ timeout: 10_000 });
    await submitUntilSent(page, submitBtn);

    const dialog = page.getByRole('dialog').filter({ hasText: 'already has qty 10 still open' });
    await expect(dialog).toContainText('spread too wide');
    const place = dialog.getByRole('button', { name: 'Place order' });
    expect(await place.evaluate((el) => {
      const b = el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2));
    })).toBe(true);
    expect(sent).toHaveLength(1);
    await place.click();
    await expect.poll(() => sent.length).toBe(2);
    expect([sent[1].confirm_repeat, sent[1].confirm_spread]).toEqual([true, true]);
  });

  test('source: api.js exposes an untruncated err.fullMessage so the toast layer has something non-trimmed to read', () => {
    const api = readFileSync(`${ROOT}/api.js`, 'utf-8');
    // _trimDetail (~32-35 chars) stays reserved for the short, persistent
    // inline banner convention (CLAUDE.md) — this assertion only checks
    // that a parallel, untruncated path still exists for callers with
    // more room (the R6 fix's own stated purpose).
    expect(api).toMatch(/err\)\.fullMessage\s*=/);
    expect(api).toContain('_fullDetail(detail)');
  });

  test('source: Toast.svelte does not visually re-clip the message (no nowrap/ellipsis on .rbq-toast-msg)', () => {
    const toastSvelte = readFileSync(`${ROOT}/Toast.svelte`, 'utf-8');
    const idx = toastSvelte.indexOf('.rbq-toast-msg {');
    expect(idx).toBeGreaterThan(-1);
    const block = toastSvelte.slice(idx, toastSvelte.indexOf('}', idx));
    expect(block).not.toContain('white-space: nowrap');
    expect(block).not.toContain('text-overflow: ellipsis');
  });
});
