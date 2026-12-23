// Order submission must be disabled (ticket's own footer button AND
// SymbolPanel's shared common-action Submit button) until market depth
// (bid/ask) has loaded for the ACTIVE strike. Every template/ticket is
// LIMIT or GTT (no MARKET) — submitting before depth arrives previously
// reached the server and failed with "limit price required" instead of
// the button being disabled with a clear reason.
// Source-level guard: reads the real component source.

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';

// Footer Submit markup + its scoped CSS moved into TicketFooterActions.svelte (2026-12-21 split);
// appended after OrderTicket.svelte so the indexOf-based ordering checks above are unaffected.
const ticketSrc = readFileSync(
  new URL('../src/lib/order/OrderTicket.svelte', import.meta.url).pathname, 'utf8'
) + '\n' + readFileSync(
  new URL('../src/lib/order/TicketFooterActions.svelte', import.meta.url).pathname, 'utf8'
);
// The common action footer markup/CSS lives in SymbolPanelFooter.svelte — scan both.
const panelSrc = readFileSync(
  new URL('../src/lib/SymbolPanel.svelte', import.meta.url).pathname, 'utf8'
) + '\n' + readFileSync(
  new URL('../src/lib/SymbolPanelFooter.svelte', import.meta.url).pathname, 'utf8'
);

test.describe('OrderTicket — depth-pending submit gate', () => {
  test('_depthPending derived gates on showLimit + no quote yet, exempting modify', () => {
    expect(ticketSrc).toMatch(
      /const _depthPending = \$derived\(action !== 'modify' && showLimit && !_lastQuote\);/
    );
  });

  // Modifying an existing resting order already has a real price (set at
  // original placement) — there's no "waiting for depth" scenario for it,
  // so action='modify' is exempt. 'close' and 'repeat' are brand-new orders
  // and MUST stay gated — lock the exact shape so a future "simplification"
  // (e.g. to `action === 'open'`) can't silently drop the gate for them.
  test('depth gate still covers close/repeat — only modify is exempt', () => {
    const line = ticketSrc.match(/const _depthPending = \$derived\(([^)]*)\);/)[1];
    expect(line).toContain("showLimit && !_lastQuote");
    expect(line).not.toMatch(/action === /);
  });

  test('_lastQuote resets to null on strike/symbol change', () => {
    expect(ticketSrc).toMatch(
      /untrack\(\(\) => \{\s*_lastQuote = null;\s*_depthPolledSym = '';/
    );
  });

  test('submit() refuses while depth is pending, before the broker call', () => {
    const idx = ticketSrc.indexOf('async function submit()');
    expect(idx).toBeGreaterThan(-1);
    const guardIdx = ticketSrc.indexOf('if (_depthPending)', idx);
    const brokerCallIdx = ticketSrc.indexOf('buildPlacePayload', idx);
    expect(guardIdx).toBeGreaterThan(idx);
    expect(guardIdx).toBeLessThan(brokerCallIdx);
    expect(ticketSrc).toMatch(/Waiting for market depth — try again in a moment/);
  });

  test('internal footer Submit button disables on depth-pending (non-draft)', () => {
    expect(ticketSrc).toMatch(
      /disabled=\{_isDemo \? false : \(!!validationErr \|\| submitting \|\| _noSymbol \|\| \(!draftMode && _depthPending\)\)\}/
    );
  });

  test('depthPending is piped to the host via onTicketStateChange', () => {
    expect(ticketSrc).toMatch(/depthPending: _depthPending,/);
  });

  test('internal footer Submit button switches to gray while depth-pending, LIMIT/SL only', () => {
    expect(ticketSrc).toMatch(
      /class:ot-submit-depth-pending=\{!_isDemo && !draftMode && _depthPending\}/
    );
    // buy/sell colour classes are suppressed while a NON-draft submit is
    // depth-pending so the gray override isn't fighting a higher-specificity
    // colour rule. A draft keeps its normal buy/sell colour (issue #24):
    // it never waits on depth, so the suppression is keyed on !draftMode too.
    expect(ticketSrc).toMatch(
      /class:ot-submit-buy=\{_side === 'BUY' && !\(!_isDemo && !draftMode && _depthPending\)\}/
    );
    expect(ticketSrc).toMatch(
      /class:ot-submit-sell=\{_side === 'SELL' && !\(!_isDemo && !draftMode && _depthPending\)\}/
    );
    expect(ticketSrc).toMatch(/\.ot-submit\.ot-submit-depth-pending \{/);
  });
});

test.describe('SymbolPanel — shared Submit button respects depth-pending', () => {
  test('_ticketDepthPending derived mirrors the ticket state', () => {
    expect(panelSrc).toMatch(/!!_ticketState\.depthPending/);
  });

  test('_modalFireSubmit blocks with a toast before bumping the trigger', () => {
    const idx = panelSrc.indexOf('function _modalFireSubmit()');
    const guardIdx = panelSrc.indexOf('if (_ticketDepthPending)', idx);
    const bumpIdx = panelSrc.indexOf('_modalTriggerSubmit++', idx);
    expect(guardIdx).toBeGreaterThan(idx);
    expect(guardIdx).toBeLessThan(bumpIdx);
  });

  test('common-action Submit button disables on _ticketDepthPending', () => {
    // Button now also disables on `_basketDepthPending` (basket-leg depth
    // gate, see basket_leg_depth_pending_submit_gate.spec.js) — the
    // `_ticketDepthPending` term from the original fix is unchanged.
    expect(panelSrc).toMatch(
      /disabled=\{basketSubmitting\s*\n?\s*\|\|\s*\(basketLegs\.length === 0 && _activeTab === 'chain'\)\s*\n?\s*\|\|\s*_ticketOwnSubmitBusy\s*\n?\s*\|\|\s*_ticketDepthPending\s*\n?\s*\|\|\s*_basketDepthPending\}/
    );
  });

  test('common-action Submit button switches to gray while depth-pending', () => {
    // Class now ORs in `_basketDepthPending` too — same gray override,
    // extended to cover the basket-leg depth gate.
    expect(panelSrc).toMatch(
      /class:oes-common-submit-depth-pending=\{_ticketDepthPending \|\| _basketDepthPending\}/
    );
    expect(panelSrc).toMatch(
      /\.oes-common-submit\.oes-common-submit-depth-pending \{/
    );
  });
});
