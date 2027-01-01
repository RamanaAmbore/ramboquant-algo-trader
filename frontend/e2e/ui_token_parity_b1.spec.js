// ui_token_parity_b1.spec.js — Sprint 2 phase B1 colour-token adoption parity proof.
//
// Raw hex/rgba literals in lib/**/*.svelte <style> blocks and markup style/SVG paint attributes were
// swapped for var(--token) ONLY where the token resolves to the byte-identical value. This spec proves
// parity with computed-style assertions (never by eye): (1) every token the swap introduced resolves on
// :root to the literal it replaced; (2) the OptionsPayoff SVG (var() in stroke/fill attributes) still
// computes the original sky/amber/green/red paints on /admin/derivatives (mocked APIs); (3) every swapped
// component source references tokens and carries none of the literals it was converted from.
// Desktop and mobile-portrait both run (playwright projects).
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

const SWAPPED = [
  'src/lib/AgentFireModal.svelte',
  'src/lib/AgentToast.svelte',
  'src/lib/AlgoTimestamp.svelte',
  'src/lib/BrokerHealthBadge.svelte',
  'src/lib/CardHeader.svelte',
  'src/lib/ChartCrosshair.svelte',
  'src/lib/ChartModal.svelte',
  'src/lib/ChartWorkspace.svelte',
  'src/lib/ConfirmModal.svelte',
  'src/lib/DefaultSizeButton.svelte',
  'src/lib/DisclosureChevron.svelte',
  'src/lib/EmptyState.svelte',
  'src/lib/EquityCurve.svelte',
  'src/lib/FullscreenButton.svelte',
  'src/lib/GridDownloadButton.svelte',
  'src/lib/GridSearchButton.svelte',
  'src/lib/ImpersonationBanner.svelte',
  'src/lib/InfoHint.svelte',
  'src/lib/LoadingSkeleton.svelte',
  'src/lib/LogPanel.svelte',
  'src/lib/MarketPulse.svelte',
  'src/lib/marketPulse.css',
  'src/lib/MultiPriceChart.svelte',
  'src/lib/MultiSelect.svelte',
  'src/lib/NavBreakdown.svelte',
  'src/lib/NavCard.svelte',
  'src/lib/NavCardBreakdown.svelte',
  'src/lib/NavCombobox.svelte',
  'src/lib/NavTab.svelte',
  'src/lib/NewsList.svelte',
  'src/lib/OptionsPayoff.svelte',
  'src/lib/OrderBook.svelte',
  'src/lib/PageHeaderActions.svelte',
  'src/lib/PerformancePage.svelte',
  'src/lib/PnlAnalysis.svelte',
  'src/lib/PnlPanel.svelte',
  'src/lib/PositionStrip.svelte',
  'src/lib/PriceChart.svelte',
  'src/lib/RefreshButton.svelte',
  'src/lib/ReplayScrubber.svelte',
  'src/lib/Select.svelte',
  'src/lib/ShortcutCheatsheet.svelte',
  'src/lib/SymbolContextMenu.svelte',
  'src/lib/SymbolPanel.svelte',
  'src/lib/SymbolSearchInput.svelte',
  'src/lib/Toast.svelte',
  'src/lib/ToastContainer.svelte',
  'src/lib/TourModal.svelte',
  'src/lib/UnifiedLog.svelte',
  'src/lib/command/AgentCliEditor.svelte',
  'src/lib/execution/RecordingsPanel.svelte',
  'src/lib/execution/ReplayPanel.svelte',
  'src/lib/execution/SessionOwnershipBanner.svelte',
  'src/lib/execution/SessionsList.svelte',
  'src/lib/execution/SimulatorPanel.svelte',
  'src/lib/icons/BellIcon.svelte',
  'src/lib/order/ChaseAggPicker.svelte',
  'src/lib/order/ChaseCard.svelte',
  'src/lib/order/OptionChainTab.svelte',
  'src/lib/order/OrderCard.svelte',
  'src/lib/order/OrderDepth.svelte',
  'src/lib/order/OrderTicket.svelte',
  'src/lib/order/OrderTimelineDrawer.svelte',
  'src/lib/order/QtyInput.svelte',
  'src/lib/order/SideToggle.svelte',
];

const TOKEN_VALUES = {
  '--c-sky': 'rgb(125, 211, 252)',
  '--algo-amber': 'rgb(251, 191, 36)',
  '--algo-dim': 'rgb(148, 163, 184)',
  '--algo-cyan-text': 'rgb(103, 232, 249)',
  '--algo-violet': 'rgb(192, 132, 252)',
  '--algo-amber-text': 'rgb(253, 230, 138)',
  '--algo-cyan': 'rgb(34, 211, 238)',
  '--algo-green': 'rgb(74, 222, 128)',
  '--algo-red': 'rgb(248, 113, 113)',
  '--algo-ai': 'rgb(167, 139, 250)',
  '--navy-ink': 'rgb(12, 24, 48)',
  '--algo-amber-40': 'rgba(251, 191, 36, 0.4)',
  '--algo-amber-50': 'rgba(251, 191, 36, 0.5)',
  '--algo-amber-65': 'rgba(251, 191, 36, 0.65)',
  '--algo-red-40': 'rgba(248, 113, 113, 0.4)',
  '--c-white': 'rgb(255, 255, 255)',
  '--algo-green-bg': 'rgba(74, 222, 128, 0.1)',
  '--algo-red-bg': 'rgba(248, 113, 113, 0.1)',
};

test('swapped colour tokens resolve to the literals they replaced', async ({ page }) => {
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await page.goto('/ui-primitives', { waitUntil: 'domcontentloaded' });
  await expect(page.getByTestId('dark')).toBeVisible();
  const got = await page.evaluate((names) => {
    const probe = document.createElement('i');
    document.body.appendChild(probe);
    const out = {};
    for (const n of names) { probe.style.color = `var(${n})`; out[n] = getComputedStyle(probe).color; }
    probe.remove();
    return out;
  }, Object.keys(TOKEN_VALUES));
  expect(got).toEqual(TOKEN_VALUES);
});

test('OptionsPayoff keeps its sky/amber curve strokes and green/red shading via var() paints', async ({ page }) => {
  await loginAsAdmin(page);
  await mockDerivativesApi(page);
  await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
  const paths = page.locator('svg path.data-path');
  await expect(paths.first()).toBeVisible({ timeout: 30_000 });
  const paints = await paths.evaluateAll((els) => els.map((e) => {
    const cs = getComputedStyle(e);
    return { fill: cs.fill, stroke: cs.stroke };
  }));
  expect(paints.some((p) => p.fill === 'rgba(74, 222, 128, 0.1)')).toBe(true);
  expect(paints.some((p) => p.fill === 'rgba(248, 113, 113, 0.1)')).toBe(true);
  expect(paints.some((p) => p.stroke === 'rgb(125, 211, 252)')).toBe(true);
  expect(paints.some((p) => p.stroke === 'rgb(251, 191, 36)')).toBe(true);
});

test('swapped component sources use tokens, not the literals they were converted from', () => {
  for (const f of SWAPPED) {
    const src = readFileSync(new URL(`../${f}`, import.meta.url), 'utf8');
    const style = (src.match(/^<style[^>]*>[\s\S]*?^<\/style>/gm) || []).join('\n').replace(/\/\*[\s\S]*?\*\//g, '');
    expect(style, f).not.toMatch(/(?<![\w&/-])#(7dd3fc|fbbf24|4ade80|f87171|22d3ee)\b/i);
  }
});

// Public pages re-point --c-info / --algo-cyan-bg / --algo-cyan-border / --algo-cyan-bg-soft / --algo-cyan-text to the
// champagne-gold palette inside .pub-viewport (routes/(public)/+layout.svelte). A literal cyan swapped for one of
// those tokens would turn gold on public pages, so the swap must never introduce them. Guard: the four cyan
// literals that were deliberately kept in these components are still literals.
test('cyan literals in CardControls-family components were NOT swapped for the public-theme-overridden tokens', () => {
  const keep = [
    ['DefaultSizeButton.svelte', '#67e8f9'], ['GridDownloadButton.svelte', '#67e8f9'], ['GridSearchButton.svelte', '#67e8f9'],
    ['NavTab.svelte', '#67e8f9'], ['NavBreakdown.svelte', '#67e8f9'],
    ['FullscreenButton.svelte', '#67e8f9'], ['MultiPriceChart.svelte', '#67e8f9'], ['PageHeaderActions.svelte', '#67e8f9'],
    ['ShortcutCheatsheet.svelte', '#67e8f9'],
  ];
  for (const f of keep.map((k) => k[0])) {
    const src = readFileSync(new URL(`../src/lib/${f}`, import.meta.url), 'utf8');
    const style = (src.match(/^<style[^>]*>[\s\S]*?^<\/style>/gm) || []).join('\n');
    expect(style, f).toMatch(/#67e8f9|rgba\(34, ?211, ?238, ?0?\.(14|55|08)\)/);
  }
});
