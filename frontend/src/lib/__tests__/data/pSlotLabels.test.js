import { describe, it, expect } from 'vitest';
import {
  PILL_LABELS, POPUP_LABELS, P1_HINT_TEXT, P2_HINT_TEXT, P_GROUP_HINT_TEXT, P_CAPTION_BASE,
} from '$lib/data/pSlotLabels.js';

// @ts-ignore
import psSrc from '../../PositionStrip.svelte?raw';
// @ts-ignore
import nbSrc from '../../NavBreakdown.svelte?raw';
// @ts-ignore
import layoutSrc from '../../../routes/(algo)/+layout.svelte?raw';
// @ts-ignore
import modeChipSrc from '../../AlgoShellModeChip.svelte?raw';
// @ts-ignore
import currencyChipSrc from '../../AlgoShellCurrencyChip.svelte?raw';
// @ts-ignore
import dashSrc from '../../../routes/(algo)/dashboard/+page.svelte?raw';
// @ts-ignore
import derivSrc from '../../../routes/(algo)/admin/derivatives/+page.svelte?raw';
/** @type {Record<string,string>} */
const SRC = {
  'src/lib/PositionStrip.svelte': psSrc,
  'src/lib/NavBreakdown.svelte': nbSrc,
  'src/routes/(algo)/+layout.svelte': layoutSrc,
  'src/lib/AlgoShellModeChip.svelte': modeChipSrc,
  'src/lib/AlgoShellCurrencyChip.svelte': currencyChipSrc,
  'src/routes/(algo)/dashboard/+page.svelte': dashSrc,
  'src/routes/(algo)/admin/derivatives/+page.svelte': derivSrc,
};
const read = (/** @type {string} */ rel) => SRC[rel];

describe('pSlotLabels SSOT', () => {
  it('pill labels are short, popup labels carry the Day prefix', () => {
    expect(PILL_LABELS.market).toBe('Market P&L');
    expect(PILL_LABELS.model).toBe('Model P&L');
    expect(POPUP_LABELS.market).toBe('Day Market P&L');
    expect(POPUP_LABELS.model).toBe('Day Model P&L');
  });
  it('group hint and caption list slots in P:1..P:4 order', () => {
    expect(P_GROUP_HINT_TEXT.indexOf(P1_HINT_TEXT)).toBe(0);
    expect(P_GROUP_HINT_TEXT.indexOf(P2_HINT_TEXT)).toBeGreaterThan(0);
    const c = P_CAPTION_BASE;
    expect(c.indexOf('Day Market P&L')).toBeLessThan(c.indexOf('Day Model P&L'));
    expect(c.indexOf('Day Model P&L')).toBeLessThan(c.indexOf('Expiry P&L'));
  });
  it('PositionStrip and NavBreakdown read the module, not local literals', () => {
    const ps = read('src/lib/PositionStrip.svelte');
    expect(ps).toMatch(/from '\$lib\/data\/pSlotLabels\.js'/);
    expect(ps).not.toMatch(/const _P1_HINT_TEXT = '/);
    const nb = read('src/lib/NavBreakdown.svelte');
    expect(nb).toMatch(/POPUP_LABELS\.market/);
    expect(nb).toMatch(/P_CAPTION_BASE/);
    expect(nb).not.toMatch(/headerName: 'Day Market P&L'/);
  });
});

describe('wave-1 UI SSOT source guards (2026-12-15)', () => {
  it('layout renders mode + currency through NavCombobox and uses the sky token', () => {
    // mode + currency chips moved out of the layout into AlgoShellModeChip / AlgoShellCurrencyChip (instantiated twice each)
    const l = read('src/routes/(algo)/+layout.svelte') + read('src/lib/AlgoShellModeChip.svelte') + read('src/lib/AlgoShellCurrencyChip.svelte');
    // one NavCombobox per chip component, each chip rendered twice (desktop + mobile) by the layout
    expect((l.match(/<NavCombobox prefix="mode"/g) || []).length).toBe(1);
    expect((l.match(/<NavCombobox prefix="currency"/g) || []).length).toBe(1);
    expect((l.match(/<AlgoShellModeChip mode=/g) || []).length).toBe(2);
    expect((l.match(/<AlgoShellCurrencyChip /g) || []).length).toBe(2);
    expect(l).not.toMatch(/modeDropdownPos|currencyDropdownPos/);
    expect(l).toMatch(/background: var\(--btn-sky-bg\)/);
    expect(l).not.toMatch(/rgba\(125, 211, 252, 0\.10\)/);
  });
  it('dashboard live tail reads firm-wide stores for day values', () => {
    const d = read('src/routes/(algo)/dashboard/+page.svelte');
    expect(d).toMatch(/const pDay = portfolioStore\.positions\.total\.day_pnl/);
    expect(d).toMatch(/const hDay = portfolioStore\.holdings\.total/);
    expect(d).not.toMatch(/const _livePDay|const _liveHDay/);
  });
  it('derivatives by-underlying header tooltips name the real slots (3 and 4)', () => {
    const p = read('src/routes/(algo)/admin/derivatives/+page.svelte');
    expect(p).toMatch(/matches NavStrip P slot 3 \(lifetime P&L\)/);
    expect(p).toMatch(/matches NavStrip P slot 4 \(Expiry P&L\)/);
    expect(p).toMatch(/modelDayPnlFor: modelDayPnlStrict/);
  });
});
