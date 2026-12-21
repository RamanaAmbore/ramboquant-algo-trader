// Pure value-in/value-out derivations for MarketPulse (extracted from
// MarketPulse.svelte, no behaviour change). The component keeps every
// $state/$derived/$effect and reactive read; these functions only take the
// already-read values as arguments.
import { dayChangePct } from '$lib/data/nav';
import { leadAccount } from '$lib/account';

// ── Show multiselect ────────────────────────────────────────────────
export const ALL_SOURCE_OPTIONS = [
  { value: 'pinned',    label: 'Pinned'    },  // indices + commodities + USDINR
  { value: 'watchlist', label: 'Watchlist' },
  { value: 'positions', label: 'Positions' },
  { value: 'holdings',  label: 'Holdings'  },
  // Movers was a single toggle in the legacy unified-grid era; the
  // 6-grid layout renders winners + losers as two distinct buckets,
  // so the Show filter mirrors that split — operator can show one
  // direction or both. Both toggles roll up to the same upstream
  // `enableMovers` prop because the data source (loadMovers) is one.
  { value: 'winners',   label: 'Gainers'   },
  { value: 'losers',    label: 'Losers'    },
];

/** Source values the embedder actually enabled. */
export function availableSourceValues({ enablePinned, enableWatchlists, enableMovers }) {
  return new Set([
    ...(enablePinned     ? ['pinned']    : []),
    ...(enableWatchlists ? ['watchlist'] : []),
    'positions',
    'holdings',
    ...(enableMovers     ? ['winners', 'losers'] : []),
  ]);
}

/** Options list: sources first (no standalone 'watchlist'), then lists. */
export function buildShowOptions(availableValues, lists) {
  const opts = [];
  for (const s of ALL_SOURCE_OPTIONS) {
    // Drop the standalone 'watchlist' source — selecting any list
    // by name (wl:N) implicitly turns watchlist rows on.
    if (s.value === 'watchlist') continue;
    if (availableValues.has(s.value)) {
      opts.push({ value: `src:${s.value}`, label: s.label });
    }
  }
  for (const l of lists) {
    opts.push({
      value: `wl:${l.id}`,
      label: l.is_default ? `${l.name} ★` : l.name,
    });
  }
  return opts;
}

/** `src:` tokens → source names; any `wl:` token implies 'watchlist'. */
export function selectedSourcesOf(selectedShow) {
  const arr = selectedShow
    .filter(v => v.startsWith('src:'))
    .map(v => v.slice(4));
  if (selectedShow.some(v => v.startsWith('wl:')) && !arr.includes('watchlist')) {
    arr.push('watchlist');
  }
  return arr;
}

/** `wl:<id>` tokens → Set of numeric list ids. */
export function activeListIdsOf(selectedShow) {
  return new Set(
    selectedShow
      .filter(v => v.startsWith('wl:'))
      .map(v => Number(v.slice(3)))
      .filter(n => Number.isFinite(n))
  );
}

/** Drop tokens whose source is disabled or whose watchlist no longer exists. */
export function pruneSelectedShow(current, allowedSrc, lists) {
  const allowedWl = new Set(lists.map(l => `wl:${l.id}`));
  return current.filter(v =>
    v.startsWith('src:') ? allowedSrc.has(v.slice(4))
    : v.startsWith('wl:') ? allowedWl.has(v)
    : false
  );
}

// ── Exp P&L / Extrinsic per symbol, scoped to the positions filter ──
/**
 * Sum per-(account,symbol) rows into a map, over the accounts in the
 * positions filter (or every account when `positionsAccounts` is empty).
 * `byAccount` keys the map `${account}|${symbol}` instead of bare symbol.
 * @param {any[]} expPnlRows
 * @param {string[]} positionsAccounts
 * @param {boolean} [byAccount]
 */
export function filteredExpPnlMap(expPnlRows, positionsAccounts, byAccount = false) {
  const allow = positionsAccounts.length === 0
    ? null
    : new Set(positionsAccounts.map(a => String(a).toUpperCase()));
  /** @type {Record<string, {exp_pnl: number|null, extrinsic: number|null}>} */
  const map = {};
  for (const row of expPnlRows) {
    if (allow && !allow.has(row.account)) continue;
    const key = byAccount ? `${row.account}|${row.symbol}` : row.symbol;
    const bk = (map[key] ??= { exp_pnl: null, extrinsic: null });
    if (row.exp_pnl   != null) bk.exp_pnl   = (bk.exp_pnl   ?? 0) + row.exp_pnl;
    if (row.extrinsic != null) bk.extrinsic = (bk.extrinsic ?? 0) + row.extrinsic;
  }
  return map;
}

/** Row-aware lookup: own account's entry, else the cross-account symbol map. */
export function expPnlForRow(data, byAcctKey, byKey) {
  const sym = String(data?.tradingsymbol || '').toUpperCase();
  const acct = leadAccount(data);
  if (acct) {
    const hit = byAcctKey[`${String(acct).toUpperCase()}|${sym}`];
    if (hit) return hit;
  }
  return byKey[sym] ?? null;
}

// ── Bucket / movers ─────────────────────────────────────────────────
/** Bucket index of a unified row (1 pinned … 5 movers). */
export function bucketOf(row) {
  const mg = row?._majorGroup;
  if (mg === 'pinned')     return 1;
  if (mg === 'watchlist')  return 2;
  if (mg === 'positions')  return 3;
  if (mg === 'holdings')   return 4;
  if (mg === 'movers')     return 5;
  // Legacy fallback for callers that don't run through mainRows.
  if (row?.src?.w) return 2;
  if (row?.src?.p) return 3;
  if (row?.src?.h) return 4;
  return 5;
}

/** Top-N movers for a direction × tab, |change %| desc, symbol tie-break. */
export function topMoverRows(mainRows, direction, tab, topN) {
  const pool = mainRows.filter(r =>
    r._majorGroup === 'movers'
    && r._moverDirection === direction
    && (r._moverGroups
        ? r._moverGroups.includes(tab)
        : r._moverGroup === tab));
  return pool
    .slice()
    .sort((a, b) => {
      const pA = Math.abs(Number(a._mover_change_pct) || Number(a.change_pct) || 0);
      const pB = Math.abs(Number(b._mover_change_pct) || Number(b.change_pct) || 0);
      if (pA !== pB) return pB - pA;
      // Stable tie-break: tradingsymbol prevents row shuffling when
      // two symbols have equal |change_pct|.
      return String(a.tradingsymbol || '').localeCompare(String(b.tradingsymbol || ''));
    })
    .slice(0, topN);
}

// ── Summary grids ───────────────────────────────────────────────────
/**
 * Positions Summary rows. Day P&L / prev-MV / P&L are re-sourced from the
 * portfolio store maps (UPPERCASE account keys); TOTAL is dropped when a
 * filter is active.
 * @param {{summary:any[], filterActive:boolean, includesAcct:(a:any)=>boolean,
 *   positionsDayPnlStore:any, portfolioAggregates:any}} a
 */
export function buildPositionsSummaryRows(a) {
  const { portfolioAggregates, positionsDayPnlStore } = a;
  return a.summary
    .filter(r => {
      if (!r?.account) return false;
      if (r.account === 'TOTAL') return !a.filterActive;
      return a.includesAcct(r.account);
    })
    .map(r => {
      const acctKey = String(r.account).toUpperCase();
      const day_pnl = positionsDayPnlStore.byAccount[acctKey] ?? 0;
      const day_prev_val = portfolioAggregates.prevMvByAccount?.[acctKey] ?? 0;
      const pnl = r.account === 'TOTAL'
        ? (portfolioAggregates.livePositionsPnl ?? 0)
        : (portfolioAggregates.livePositionsPnlByAccount?.[acctKey] ?? 0);
      return {
        account: r.account,
        day_pnl,
        pnl,
        day_change_percentage: dayChangePct(day_pnl, day_prev_val),
        day_prev_val,
      };
    });
}

/**
 * Holdings Summary rows. Day % is recomputed from the same day_pnl the cell
 * shows so it can never disagree with Day P&L.
 * @param {{summary:any[], filterActive:boolean, includesAcct:(a:any)=>boolean,
 *   dayPnlByAccount:Record<string,number>}} a
 */
export function buildHoldingsSummaryRows(a) {
  return a.summary
    .filter(r => {
      if (!r?.account) return false;
      if (r.account === 'TOTAL') return !a.filterActive;
      return a.includesAcct(r.account);
    })
    .map(r => {
      const day_pnl = a.dayPnlByAccount[r.account] ?? (Number(r.day_change_val) || 0);
      const cur_val = Number(r.cur_val) || 0;
      return {
        account: r.account,
        day_pnl,
        pnl:     Number(r.pnl)            || 0,
        cur_val,
        inv_val: Number(r.inv_val)        || 0,
        day_change_percentage: dayChangePct(day_pnl, cur_val - day_pnl),
        pnl_percentage:        r.pnl_percentage        ?? null,
      };
    });
}

/**
 * Sum body rows into a synthesised TOTAL — used when an account filter is
 * active. Missing-field branches return null so the grid renders an em-dash.
 * @param {any[]} rows
 */
export function synthesiseSummaryTotalRow(rows) {
  const t = {
    account: 'TOTAL',
    day_pnl: 0, pnl: 0, cur_val: 0, inv_val: 0, day_prev_val: 0,
    day_change_percentage: null, pnl_percentage: null,
  };
  for (const r of rows) {
    t.day_pnl      += Number(r.day_pnl)      || 0;
    t.pnl          += Number(r.pnl)          || 0;
    t.cur_val      += Number(r.cur_val)      || 0;
    t.inv_val      += Number(r.inv_val)      || 0;
    t.day_prev_val += Number(r.day_prev_val) || 0;
  }
  // Holdings path — cur_val / inv_val available.
  if (t.cur_val > 0 || t.inv_val > 0) {
    const yest = t.cur_val - t.day_pnl;
    t.day_change_percentage = (yest > 0) ? (t.day_pnl / yest) * 100 : null;
    t.pnl_percentage        = (t.inv_val > 0) ? (t.pnl / t.inv_val) * 100 : null;
  }
  // Positions path — Σday_pnl / Σday_prev_val.
  else if (t.day_prev_val > 0) {
    t.day_change_percentage = dayChangePct(t.day_pnl, t.day_prev_val);
  }
  return t;
}

// ── Winners / Losers tabs ───────────────────────────────────────────
export const MOVER_TABS = /** @type {const} */ (['underlying', 'large_cap', 'midcap', 'smallcap']);

/**
 * Per-tab candidate counts for a direction (full pool, not the top-N slice).
 * A symbol may belong to several tabs (`_moverGroups` is an array).
 * @param {any[]} mainRows
 * @param {'winners'|'losers'} direction
 */
export function moverTabCounts(mainRows, direction) {
  const out = { underlying: 0, large_cap: 0, midcap: 0, smallcap: 0 };
  for (const r of mainRows) {
    if (r._majorGroup !== 'movers') continue;
    if (r._moverDirection !== direction) continue;
    const gs = /** @type {string[]} */ (r._moverGroups ?? [r._moverGroup].filter(Boolean));
    for (const g of gs) {
      if (g === 'underlying' || g === 'large_cap' || g === 'midcap' || g === 'smallcap') {
        out[g]++;
      }
    }
  }
  return out;
}

/** Auto-pick the tab with the most candidates; 'underlying' when all zero. */
export function bestMoverTab(counts) {
  let best = 'underlying';
  let max  = -1;
  for (const t of MOVER_TABS) {
    const c = counts[t] ?? 0;
    if (c > max) { max = c; best = t; }
  }
  return best;
}

/**
 * Underlyings the operator has an OPEN option/future position on (qty != 0),
 * resolved through the instruments lookup.
 * @param {any[]} positions
 * @param {((s: string) => any) | null} getInstrument
 */
export function underlyingsWithActivePositions(positions, getInstrument) {
  const set = new Set();
  if (!getInstrument) return set;
  for (const p of positions) {
    const qty = Number(p?.quantity ?? p?.qty_pos ?? 0);
    if (!qty) continue;
    const sym = String(p?.tradingsymbol || p?.symbol || '').toUpperCase();
    if (!sym) continue;
    const inst = getInstrument(sym);
    const u = inst?.u ? String(inst.u).toUpperCase() : '';
    if (u) set.add(u);
  }
  return set;
}
