import { buildFunds } from '$lib/data/fundsAggregate.js';
import { describe, it, expect, vi, afterEach } from 'vitest';
import {
  marginView, fundsFmt, legFacts, basketClass, basketTotals,
  buildBasketRequest, basketView, createPreviewRunner,
} from '../../order/orderMargin.js';
import { formatSubmitSummary } from '../../order/orderTicketSubmit.js';
import { resolveCashAvailable } from '../../order/modalNotice.js';

const text = (v) => v.parts.map((p) => p.text ?? `${p.key} ${p.val}`).join(' · ');

describe('marginView states', () => {
  it('computing is neutral and carries no number', () => {
    const v = marginView({ computing: true, cashFlowKind: 'cash_cost', required: 5000, available: 9000 });
    expect(v).toMatchObject({ state: 'computing', tone: 'neutral' });
    expect(text(v)).toBe('Computing cost…');
  });
  it('a reason wins over any stale figure', () => {
    const v = marginView({ reason: 'Enter quantity for margin', required: 5000 });
    expect(v.state).toBe('idle');
    expect(text(v)).toBe('Enter quantity for margin');
  });
  it('a missing or failed figure is unavailable, never 0', () => {
    for (const a of [{ required: null }, { required: undefined }, { required: 100, error: 'boom' }]) {
      const v = marginView(a);
      expect(v).toMatchObject({ state: 'unavailable', tone: 'err' });
      expect(text(v)).toBe('Margin unavailable');
    }
  });
  it('value with headroom', () => {
    const v = marginView({ required: 1000, available: 10000, shortfall: 0 });
    expect(v).toMatchObject({ state: 'value', tone: 'ok' });
    expect(text(v)).toBe('Req 1,000 · Avail 10,000');
  });
  it('short by X, for margin and for cash orders', () => {
    const m = marginView({ required: 1500, available: 1000, shortfall: 500 });
    expect(m).toMatchObject({ state: 'short', tone: 'err' });
    expect(text(m)).toBe('Req 1,500 · Short 500 · Avail 1,000');
    const c = marginView({ cashFlowKind: 'cash_cost', required: 1500, available: 1000 });
    expect(text(c)).toBe('Cost 1,500 · Short 500 · Cash 1,000');
  });
  it('no verdict without an available figure', () => {
    const v = marginView({ cashFlowKind: 'cash_cost', required: 1500, available: null });
    expect(v).toMatchObject({ state: 'value', tone: 'neutral' });
    expect(text(v)).toBe('Cost 1,500');
  });
  it('closing wording: estimate, releases, never "released 0"', () => {
    expect(text(marginView({ cashFlowKind: 'cash_released', required: 0, estCredit: 25000 }))).toBe('Credit 25,000');
    expect(text(marginView({ cashFlowKind: 'cash_released', required: 0 }))).toBe('Releases cash');
    expect(text(marginView({ cashFlowKind: 'margin_released', required: 0 }))).toBe('Releases margin');
    expect(text(marginView({ required: -200 }))).toBe('Released 200');
  });
  it('a verified-close note suppresses the shortfall alarm', () => {
    const v = marginView({ required: 1500, available: 1000, shortfall: 500, closeNote: 'priced naked' });
    expect(v).toMatchObject({ state: 'value', tone: 'ok', note: 'priced naked' });
  });
  it('phones shorten lakh and crore only', () => {
    expect(fundsFmt(152340, true)).toBe('1.52L');
    expect(fundsFmt(25000, true)).toBe('25,000');
    expect(fundsFmt(152340, false)).toBe('1,52,340');
  });
});

const CE = { sym: 'NIFTY26JAN24000CE', side: 'BUY', lots: 1, lotSize: 75, limit: 100, exchange: 'NFO' };
const args = (legs, over = {}) => ({
  legs, accountOf: (l) => l.account ?? 'A1', positionRows: [],
  fieldsOf: () => ({ product: 'NRML', intent: null }), lotCheck: () => ({ ok: true }),
  draft: false, demo: false, ...over,
});

describe('basket request and view', () => {
  it('one leg asks the ticket preflight in contracts', () => {
    const r = buildBasketRequest(args([{ ...CE, lots: 2 }]));
    expect(r.single).toMatchObject({ account: 'A1', quantity: 150, side: 'BUY', price: 100, intent: 'open', expect_lot_size: 75 });
    expect(r.groups).toBeUndefined();
  });
  it('several legs ask the basket endpoint per account, F&O in lots', () => {
    const r = buildBasketRequest(args([CE, { ...CE, side: 'SELL', account: 'A2', lots: 3 }]));
    expect(r.groups.map((g) => g.account)).toEqual(['A1', 'A2']);
    expect(r.groups[1].legs[0]).toMatchObject({ transaction_type: 'SELL', quantity: 3 });
  });
  it('says why when it cannot compute, including draft', () => {
    expect(buildBasketRequest(args([{ ...CE, limit: 0 }])).reason).toBe('Set a limit price for margin');
    expect(buildBasketRequest(args([CE], { accountOf: () => '' })).reason).toBe('Pick an account for margin');
    expect(buildBasketRequest(args([CE], { lotCheck: () => ({ ok: false }) })).reason).toBe('Lot size not resolved yet');
    expect(buildBasketRequest(args([CE], { draft: true })).reason).toBe('draft');
    expect(buildBasketRequest(args([]))).toBeNull();
  });
  it('classifies a close against the held position', () => {
    const f = legFacts({ ...CE, side: 'SELL' }, 'A1', [{ account: 'A1', tradingsymbol: CE.sym, quantity: 75 }]);
    expect(f.cashFlowKind).toBe('cash_released');
    expect(basketClass([{ facts: f, price: 10 }])).toMatchObject({ estCredit: 750, allClosing: true });
  });
  it('an opening basket with a zero or null requirement is unavailable', () => {
    for (const required of [0, null]) {
      const t = basketTotals([{ account: 'A1', required }], () => 1000, false);
      expect(t.error).toBeTruthy();
    }
    expect(basketTotals([], () => 1000, false).error).toBeTruthy();
    expect(basketTotals([{ account: 'A1', required: 500, error: 'partial' }], () => 1000, false).error).toBe('partial');
  });
  it('sums accounts, shortfall per account, available from the funds row', () => {
    const t = basketTotals(
      [{ account: 'A1', required: 500, available: 0 }, { account: 'A2', required: 900, available: 0 }],
      (a) => (a === 'A1' ? 1000 : 400), false);
    expect(t).toMatchObject({ required: 1400, available: 1400, shortfall: 500, error: null });
    expect(basketTotals([{ account: 'A1', required: 5 }], () => null, false).available).toBeNull();
  });
  it('view: computing until the answer, then the figure against live cash', () => {
    const req = buildBasketRequest(args([CE]));
    expect(basketView(req, { phase: 'computing' }, null).view.state).toBe('computing');
    const { view } = basketView(req, { phase: 'ready', data: { diagnostics: { basket_margin_used: 7500 } } },
      buildFunds([{ account: 'A1', cash: 99999, live_cash: 20000 }]));
    expect(text(view)).toBe('Cost 7,500 · Cash 20,000');
    expect(basketView(req, { phase: 'ready', error: 'x' }, null).view.state).toBe('unavailable');
    const inc = basketView(req, { phase: 'ready', data: { diagnostics: { basket_margin_used: 0, margin_check_inconclusive: 'y' } } }, null);
    expect(inc.view.state).toBe('unavailable');
  });
});

describe('createPreviewRunner', () => {
  afterEach(() => vi.useRealTimers());
  it('ignores a slow older answer and reports a null one as an error', async () => {
    vi.useFakeTimers();
    const seen = [];
    const runner = createPreviewRunner((s) => seen.push(s), 10);
    let release;
    runner.run(() => new Promise((res) => { release = res; }));
    await vi.advanceTimersByTimeAsync(10);
    runner.run(async () => ({ n: 2 }));
    /** @type {any} */ (release)({ n: 1 });
    await vi.advanceTimersByTimeAsync(10);
    expect(seen.filter((s) => s.phase === 'ready')).toEqual([{ phase: 'ready', data: { n: 2 } }]);
    runner.run(async () => null);
    await vi.advanceTimersByTimeAsync(10);
    expect(seen[seen.length - 1]).toEqual({ phase: 'ready', error: 'preview timed out' });
    runner.run(null);
    expect(seen.at(-1)).toEqual({ phase: 'idle' });
  });
});

describe('order line', () => {
  it('never invents "1 lot" when lots are unset', () => {
    expect(formatSubmitSummary({ side: 'BUY', symbol: 'GOLDM26DECFUT', lots: 0, isFO: true })).toBe('BUY GOLDM26DECFUT');
  });
});

describe('draft figures (no broker call)', () => {
  it('shows price x quantity for premium orders and says so for margin orders', () => {
    const buy = marginView({ draft: true, cashFlowKind: 'cash_cost', draftAmount: 7500 });
    expect(buy.state).toBe('value');
    expect(buy.parts).toEqual([{ key: 'Est. cost', val: '7,500' }]);
    expect(marginView({ draft: true, cashFlowKind: 'margin_required', draftAmount: 7500 }).parts).toEqual([{ text: 'Draft: no margin check' }]);
    expect(marginView({ draft: true, cashFlowKind: 'cash_cost', draftAmount: 0 }).state).toBe('idle');
  });
});

describe('unknown lot size', () => {
  it('counts no contracts for an F&O leg and keeps equity in shares', () => {
    const fo = legFacts({ sym: 'NIFTY25DECFUT', side: 'BUY', lots: 2, lotSize: 0 }, 'ZG0790', []);
    expect(fo.contracts).toBe(0);
    expect(legFacts({ sym: 'RELIANCE', side: 'BUY', lots: 5, lotSize: 0 }, 'ZG0790', []).contracts).toBe(5);
  });
});

describe('cash figure', () => {
  it('follows the NavStrip rule: live cash unless it is 0', () => {
    expect(resolveCashAvailable({ cash: 100000, liveCash: 2000, fundsAccount: 'ZG0790' })).toBe(2000);
    expect(resolveCashAvailable({ cash: 100000, liveCash: 0, fundsAccount: 'ZG0790' })).toBe(100000);
  });
});

describe('a funds row with no margin figure', () => {
  it('is unknown in the action bar, never a 0 that reads as short', () => {
    const funds = buildFunds([{ account: 'A1', avail_margin: null, cash: 10 }]);
    expect(funds?.byAccount.A1.avail_known).toBe(false);
    const req = /** @type {any} */ ({ cls: { cashFlowKind: 'margin_required', estCredit: null, allClosing: false }, reason: '' });
    const { view } = basketView(req, { phase: 'ready', data: { groups: [{ account: 'A1', required: 500 }] } }, funds);
    expect(view?.state).toBe('value');
    expect(view?.parts.some((p) => p.key === 'Short' || p.key === 'Avail')).toBe(false);
  });
});
