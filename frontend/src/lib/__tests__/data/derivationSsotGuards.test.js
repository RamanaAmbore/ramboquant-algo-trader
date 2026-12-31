/**
 * Source guards for the 2026-12 derivation/SSOT audit fixes whose behaviour is
 * only observable inside a mounted component. Each asserts the shipped
 * source reads the shared helper/signal rather than a hand-rolled copy.
 */
import { describe, it, expect } from 'vitest';
// @ts-ignore
import mpSrc from '../../MarketPulse.svelte?raw';
// @ts-ignore
import ocSrc from '../../order/OrderCard.svelte?raw';
// @ts-ignore
import dashSrc from '../../../routes/(algo)/dashboard/+page.svelte?raw';

describe('instruments-cache reads in $derived track $instrumentsCacheVersion', () => {
  it('MarketPulse _underlyingsWithActivePositions', () => {
    const i = mpSrc.indexOf('const _underlyingsWithActivePositions = $derived.by');
    expect(i).toBeGreaterThan(0);
    expect(mpSrc.slice(i, i + 700)).toContain('$instrumentsCacheVersion');
  });
  it('OrderCard _qv', () => {
    const i = ocSrc.indexOf('const _qv = $derived.by');
    expect(i).toBeGreaterThan(0);
    expect(ocSrc.slice(i, i + 500)).toContain('$instrumentsCacheVersion');
  });
});

describe('dashboard day-change % comes from symbolStore, never a raw ohlc.close', () => {
  it('no ohlc.close recompute remains; reads liveSnap/getSnapshot day_change_pct', () => {
    expect(dashSrc).not.toMatch(/q\.ohlc|\.ohlc\?\.close|\(ltp - close\) \/ close/);
    expect(dashSrc).toContain('day_change_pct');
    expect(dashSrc).toContain('publishPulseQuotes');
    expect(dashSrc).toContain('liveSnap(');
  });
});

// @ts-ignore
import plSrc from '../../derivatives/pageLoad.js?raw';
// @ts-ignore
import spSrc from '../../SymbolPanel.svelte?raw';
// @ts-ignore
import cwSrc from '../../ChartWorkspace.svelte?raw';
// @ts-ignore
import derivSrc from '../../../routes/(algo)/admin/derivatives/+page.svelte?raw';
import { isOptionSymbol, isFutureSymbol } from '$lib/data/decomposeSymbol.js';

const stripComments = (/** @type {string} */ s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/.*$/gm, '$1');

describe('no bare CE/PE/FUT suffix regex classifies a symbol', () => {
  for (const [name, src] of [['pageLoad.js', plSrc], ['SymbolPanel', spSrc], ['ChartWorkspace', cwSrc], ['derivatives page', derivSrc], ['MarketPulse', mpSrc]]) {
    it(name, () => {
      const code = stripComments(src);
      expect(code).not.toMatch(/\/\(CE\|PE\)\$\/|\/FUT\$\/|\/CE\$\/|\/PE\$\/\.test|endsWith\('FUT'\)/);
    });
  }
  it('classifier semantics', () => {
    expect(isOptionSymbol('RELIANCE')).toBe(false);
    expect(isFutureSymbol('NIFTY26DECFUT')).toBe(true);
  });
});

// @ts-ignore
import otSrc from '../../order/OrderTicket.svelte?raw';
// @ts-ignore
import ncSrc from '../../NavCard.svelte?raw';
// @ts-ignore
import nbSrc from '../../NavBreakdown.svelte?raw';

describe('2026-12 derivation audit — remaining source guards', () => {
  it('OrderTicket carries no days-to-expiry of its own (#149: it was never shown)', () => {
    expect(otSrc).not.toMatch(/const _dte\b/);
    expect(otSrc).not.toContain("T15:30:00+05:30");
  });
  it('NavCard day-change % is null (never 0) without a NAV basis', () => {
    expect(ncSrc).toContain('shareDayPct = $derived(navDayPct(shareDayPnl, shareNav))');
    expect(ncSrc).toContain('firmDayPct  = $derived(navDayPct(firmDayPnl, firmNav))');
    expect(ncSrc).toContain('function pctLabel');
    expect(ncSrc).not.toContain('Math.abs(firmDayPct ?? 0)');
  });
  it('NavBreakdown holdings Value has no local market-value re-derivation', () => {
    const i = nbSrc.indexOf('const _hByAcct = $derived.by');
    const blk = nbSrc.slice(i, i + 1500);
    expect(blk).toContain('liveHoldingsValueByAccount?.[key] ?? null');
    expect(blk).not.toContain('liveSnap(');
    expect(blk).not.toContain('last_price');
  });
  it('derivatives _netStrategyCost reads legCost, not a private avg_cost ?? 0', () => {
    const i = derivSrc.indexOf('const _netStrategyCost = $derived.by');
    const blk = derivSrc.slice(i, i + 900);
    expect(blk).toContain('legCost(c, legAnalyticsBySymbol[c.symbol])');
    expect(blk).not.toContain('Number(c.avg_cost ?? 0)');
  });
});

// ---------------------------------------------------------------------------------------------------------------
// Hygiene ratchet (2026-12-19): SSOT-pattern counts per file across ALL of frontend/src, shrink-only.
// New offenders fail the push; existing ones are allow-listed at their current counts. Regenerate (lowers only):
//   UPDATE_SSOT_ALLOWLIST=1 npx vitest run src/lib/__tests__/data/derivationSsotGuards.test.js
// ---------------------------------------------------------------------------------------------------------------
// @ts-ignore
import { writeFileSync } from 'node:fs';
// @ts-ignore
import { fileURLToPath } from 'node:url';
import ssotAllow from './ssotPatterns.allowlist.json';

const ALL_SRC = import.meta.glob(
  ['../../../**/*.svelte', '../../../**/*.js', '!../../../**/__tests__/**', '!../../../lib/generated/**'],
  { query: '?raw', import: 'default', eager: true },
);

export const SSOT_RULES = {
  // symbol-kind classification belongs to decomposeSymbol.js (isOptionSymbol / isFutureSymbol)
  bareCePe: /\/\(CE\|PE\)\$\/|\/CE\$\/|\/PE\$\/|endsWith\(['"](?:CE|PE)['"]\)/g,
  // book totals come from bookRows sumRows/totalsBy (#187), not a local reduce
  localBookReduce: /\.reduce\(\s*\([^)]*\)\s*=>[^;\n]*\??\.(?:_?day_pnl|_?live_pnl|pnl|day_change_val)\b/g,
  // money/date helpers have one home each
  localHelperCopy: /\b(?:function|const)\s+(?:_fmtInr|todayIST|isRealAcct|fmtMoney)\b/g,
};

// #186/#187: quote and close fields are read by the owner modules only; every
// other file takes underlyingQuote() / the store-derived value.
export const QUOTE_RULES = {
  rawCloseRead: /\??\.(?:prev_close|previous_close|spot_prev_close)\b|\bohlc\??\.close\b/g,
  rawChangeRead: /\??\.(?:change_pct|change_percent|day_change_pct|day_change_percentage|day_pct)\b/g,
  storeCloseRead: /\b(?:liveSnap|getSnapshot)\([^()]*(?:\([^()]*\))?[^()]*\)\??\.close\b|\b_?snap\??\.close\b/g,
};
export const QUOTE_OWNERS = [
  'data/underlyingSpotStore.svelte.js', 'data/resolveUnderlying.js', 'data/underlyingQuoteUtils.js',
  'data/symbolStore.svelte.js', 'data/symbolStoreArbitration.js', 'data/marketDataStores.svelte.js',
];
// The files that DEFINE isRealAcct / todayIST are not copies of them.
export const HELPER_OWNERS = ['account.js', 'dateFormat.js'];
const ALL_RULES = { ...SSOT_RULES, ...QUOTE_RULES };

/** @param {string} src @returns {Record<string, number>} */
export function ssotCounts(src) {
  const code = stripComments(src);
  /** @type {Record<string, number>} */
  const out = {};
  for (const [k, re] of Object.entries(ALL_RULES)) out[k] = (code.match(re) ?? []).length;
  return out;
}

const ssotCurrent = /** @type {Record<string, Record<string, number>>} */ ({});
for (const [p, src] of Object.entries(ALL_SRC)) {
  const c = ssotCounts(/** @type {string} */ (src));
  const file = p.replace(/^(\.\.\/)+/, '');
  if (HELPER_OWNERS.includes(file)) c.localHelperCopy = 0;
  if (QUOTE_OWNERS.includes(file)) for (const rule of Object.keys(QUOTE_RULES)) c[rule] = 0;
  if (Object.values(c).some((n) => n > 0)) ssotCurrent[file] = c;
}

if (/** @type {any} */ (process.env).UPDATE_SSOT_ALLOWLIST === '1') {
  /** @type {Record<string, Record<string, number>>} */
  const next = {};
  // A rule absent from the whole allow-list is being seeded; after that it only shrinks.
  const seeded = new Set(/** @type {any} */ (ssotAllow).rules ?? []);
  for (const [f, c] of Object.entries(ssotCurrent)) {
    for (const [rule, n] of Object.entries(c)) {
      const before = /** @type {any} */ (ssotAllow).files?.[f]?.[rule];
      if (n > (before ?? 0) && seeded.has(rule)) throw new Error(`refusing to raise ${rule} for ${f}: ${before ?? 0} -> ${n}`);
      if (n > 0) (next[f] ??= {})[rule] = n;
    }
  }
  writeFileSync(fileURLToPath(new URL('./ssotPatterns.allowlist.json', import.meta.url)), JSON.stringify({ rules: Object.keys(ALL_RULES), files: next }, null, 2) + '\n');
}

describe('SSOT pattern ratchet (counts may only go down)', () => {
  for (const rule of Object.keys(ALL_RULES)) {
    it(`no file exceeds its allow-listed ${rule} count`, () => {
      const over = [];
      for (const [f, c] of Object.entries(ssotCurrent)) {
        const allowed = /** @type {any} */ (ssotAllow).files?.[f]?.[rule] ?? 0;
        if (c[rule] > allowed) over.push(`${f}: ${c[rule]} > ${allowed}`);
      }
      expect(over, `new ${rule} offender — use the shared SSOT helper (underlyingQuote / decomposeSymbol / format) instead`).toEqual([]);
    });
  }
  it('every rule is recorded as seeded, so a rule at zero cannot be re-seeded', () => {
    expect(/** @type {any} */ (ssotAllow).rules).toEqual(Object.keys(ALL_RULES));
  });
  it('the counter detects the patterns it guards (sanity)', () => {
    expect(ssotCounts("const x = /(CE|PE)$/.test(s); s.endsWith('PE'); function fmtMoney(v){}")).toMatchObject({ bareCePe: 2, localHelperCopy: 1 });
    expect(ssotCounts("r.prev_close; q?.ohlc?.close; row.day_pct; liveSnap(s)?.close")).toMatchObject({ rawCloseRead: 2, rawChangeRead: 1, storeCloseRead: 1 });
    expect(ssotCounts('// /CE$/ in a comment\nconst ok = 1')).toMatchObject({ bareCePe: 0, localHelperCopy: 0 });
  });
});

describe('one book, one fetch, one row selector (#187 P2)', () => {
  const entries = Object.entries(ALL_SRC).map(([p, src]) => [p.replace(/^(\.\.\/)+/, ''), stripComments(/** @type {string} */ (src))]);
  const offenders = (/** @type {RegExp} */ re, /** @type {string[]} */ allow = []) =>
    entries.filter(([f, code]) => !allow.includes(f) && re.test(code)).map(([f]) => f);

  it('no duplicate book stores or pass-through day P&L stores come back', () => {
    expect(offenders(/\b(?:pulsePositionsStore|pulseHoldingsStore|positionsDayPnlStore|holdingsDayPnlStore|positionsDerivedStore|dashboardPositionsSummary)\b/)).toEqual([]);
  });

  it('pages and grids take the book from the shared store, not their own fetch', () => {
    const surfaces = [
      'PerformancePage.svelte', 'MarketPulse.svelte', 'PositionStrip.svelte', 'NavCard.svelte', 'NavBreakdown.svelte',
      'routes/(algo)/dashboard/+page.svelte', 'routes/(algo)/admin/derivatives/+page.svelte',
    ];
    const found = entries.filter(([f]) => surfaces.some((s) => f === s || f === `lib/${s}`));
    expect(found.length).toBe(surfaces.length);
    for (const [f, code] of found) {
      expect(code, `${f} fetches the book itself`).not.toMatch(/\bfetch(?:Positions|Holdings)\s*\(/);
      if (f.endsWith('PerformancePage.svelte')) expect(code).not.toMatch(/\bfetchFunds\s*\(/);
    }
  });

  it('the lifetime tick formula lives in bookRows only', () => {
    expect(offenders(/positionsLifetimePnlByAccount|summaryTotalFromBody|buildPositionsSummaryRows|buildHoldingsSummaryRows/)).toEqual([]);
  });
});

describe('one NAV source (#187 P3)', () => {
  const entries = Object.entries(ALL_SRC).map(([p, src]) => [p.replace(/^(\.\.\/)+/, ''), stripComments(/** @type {string} */ (src))]);
  const users = (/** @type {RegExp} */ re) => entries.filter(([, code]) => re.test(code)).map(([f]) => f).sort();

  it('only navStore calls the NAV fetchers', () => {
    expect(users(/\b(?:fetchFirmNavPublic|fetchMyNav|fetchNavByAccount|fetchNavHistory)\b/))
      .toEqual(['api.js', 'data/navStore.svelte.js']);
    expect(users(/\/api\/investor\/\$\{token\}\/(?:slice|history)/)).toEqual(['data/navResource.js']);
  });

  it('firm_day_pnl is read by navStore only; surfaces take navStore.dayPnl', () => {
    expect(users(/\bfirm_day_pnl\b/)).toEqual(['data/navStore.svelte.js']);
  });

  it('the dashboard hero labels its market-value Day % apart from NAV day %', () => {
    expect(dashSrc).toContain('{PCT_LABELS.dayPnl.toUpperCase()} (MV)');
    expect(dashSrc).not.toContain('class="eq-stat-k">TODAY %');
  });
});
