import { describe, it, expect, vi } from 'vitest';

vi.mock('$lib/data/lotsForRow', () => ({ lotsForRow: () => 2, fmtLots: (n) => String(n) }));
import {
  createPulseSymFormatter, symCellBadges, symCellClasses, moverRowClasses, sourceRowClasses,
  buildSymCellHtml, buildSparkHtml,
} from '../../data/pulseCellRenderers.js';

const baseCtx = {
  fmtSym: (s) => `F(${s})`,
  fnoLotFor: () => 0,
  underlyingsWithActivePositions: new Set(),
  globalListIds: new Set(),
  isDesignated: false,
  isDemo: false,
  hasInstrument: false,
};

describe('createPulseSymFormatter', () => {
  it('memoises, returns empty for empty input and can clear', () => {
    const f = createPulseSymFormatter();
    expect(f.fmtSym('')).toBe('');
    const a = f.fmtSym('NIFTY25JUN22000CE', 'NFO');
    expect(f.fmtSym('NIFTY25JUN22000CE', 'NFO')).toBe(a);
    f.clear();
    expect(f.fmtSym('NIFTY25JUN22000CE', 'NFO')).toBe(a);
  });
});

describe('badges and classes', () => {
  it('symCellBadges builds P/H/W/U/M/O badges and the lot chip', () => {
    const ctx = { ...baseCtx, fnoLotFor: () => 100, underlyingsWithActivePositions: new Set(['TCS']) };
    const row = { tradingsymbol: 'tcs', src: { p: 1, h: 1, w: 1, u: 1, m: 1 }, qty_pos: 5, qty_hold: 200,
      is_orphan: true, _mover_change_pct: 1.5, _mover_sticky: true };
    const { lotChip, badgeHtml } = symCellBadges(row, ctx);
    expect(lotChip).toContain('badge-fno-lot-pos');
    for (const c of ['badge-p', 'badge-h', 'badge-w', 'badge-u', 'badge-m-pos', 'badge-o']) expect(badgeHtml).toContain(c);
    expect(badgeHtml).toContain('(sticky)');
    expect(symCellBadges({ src: {} }, ctx)).toEqual({ lotChip: '', badgeHtml: '' });
  });
  it('symCellClasses tints CE/PE only when asked and titles resolved MCX roots', () => {
    expect(symCellClasses({ opt_type: 'CE' }, 'x').optClass).toBe('sym-ce');
    expect(symCellClasses({ opt_type: 'PE' }, 'x').optClass).toBe('sym-pe');
    expect(symCellClasses({ opt_type: 'PE' }, 'x', false).optClass).toBe('');
    expect(symCellClasses({ exchange: 'NSE', tradingsymbol: 'TCS' }, 'TCS').symTitle).toBe('');
  });
  it('moverRowClasses and sourceRowClasses emit the divider / source classes', () => {
    expect(moverRowClasses({ _moverDirectionFirst: true, _moverDirection: 'winners', _moverGroup: 'midcap' }))
      .toEqual(['mover-direction-divider', 'mover-dir-row-winners', 'mover-midcap']);
    expect(sourceRowClasses({ qty_pos: -1, is_orphan: true }, { p: 1 }, baseCtx)).toEqual(['pos-short', 'row-pos-orphan']);
    expect(sourceRowClasses({ pnl: 5, tradingsymbol: 'tcs' }, { h: 1 }, { ...baseCtx, hasInstrument: true, fnoLotFor: () => 1 }))
      .toEqual(['row-hold-up', 'row-hold-fno']);
    expect(sourceRowClasses({ price_source: 'snapshot' }, { w: 1, p: 1 }, baseCtx)).toContain('row-snapshot');
  });
});

describe('buildSymCellHtml', () => {
  it('renders main symbol, actions and move buttons, honours demo / draft / alias', () => {
    const row = { tradingsymbol: 'TCS', exchange: 'NSE', src: { w: 1 }, watchlist_item_id: 4, watchlist_list_id: 2 };
    const html = buildSymCellHtml(row, true, baseCtx);
    expect(html).toContain('<span class="sym-main ">F(TCS)</span>');
    expect(html).toContain('sym-remove'); expect(html).toContain('sym-actions'); expect(html).toContain('sym-move');
    const demo = buildSymCellHtml(row, true, { ...baseCtx, isDemo: true });
    expect(demo).not.toContain('sym-remove'); expect(demo).not.toContain('sym-move');
    const global = buildSymCellHtml(row, true, { ...baseCtx, globalListIds: new Set([2]) });
    expect(global).not.toContain('sym-remove');
    expect(buildSymCellHtml(row, true, { ...baseCtx, globalListIds: new Set([2]), isDesignated: true })).toContain('sym-remove');
    const draft = buildSymCellHtml({ tradingsymbol: 'X', source: 'draft', draftId: 9, _provisional: true, src: { p: 1 }, qty_pos: 1 }, true, baseCtx);
    expect(draft).toContain('draft-row-hit'); expect(draft).toContain('sym-provisional'); expect(draft).not.toContain('sym-move');
    expect(draft).toContain('Long position');
    const alias = buildSymCellHtml({ tradingsymbol: 'TCS', alias: 'Tata' }, true, baseCtx);
    expect(alias).toContain('Tata'); expect(alias).toContain('sym-alias');
  });
});

describe('buildSparkHtml', () => {
  it('shows a dash with no history', () => {
    expect(buildSparkHtml({ tradingsymbol: 'x' }, {}, {})).toContain('—');
  });
  it('renders a polyline, replaces the tail with the live quote_symbol LTP, centres flat series', () => {
    const up = buildSparkHtml({ tradingsymbol: 'a' }, { A: [1, 2, 3] }, {});
    expect(up).toContain('<polyline'); expect(up).toContain('rgba(91,142,149,0.85)');
    const down = buildSparkHtml({ tradingsymbol: 'a', quote_symbol: 'ax' }, { A: [3, 2, 3] }, { AX: 1 });
    expect(down).toContain('rgba(196,122,61,0.85)');
    const flat = buildSparkHtml({ tradingsymbol: 'a' }, { A: [5] }, {});
    expect(flat).toContain('rgba(126,151,184,0.55)');
    expect(flat).toContain(',7.0');
  });
});
