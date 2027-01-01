/**
 * navStore — the ONE client-side source of NAV figures (#187). NavCard, the
 * dashboard NAV chip (NavTab), the Performance NAV grid and the investor portal
 * read it; nothing else calls the NAV endpoints. The server stays the authority
 * for every NAV formula; this module only fetches and picks.
 *
 *   firm      GET /auth/firm-nav (public)      mine      GET /auth/me/nav
 *   byAccount GET /nav/by-account              history   GET /nav/?days=
 *   investor  GET /investor/{token}/slice + history
 *
 * `dayPnl` / `dayPct` are the firm Day P&L and Day P&L over firm NAV (percent).
 */

import { POLL_MINUTE_MS } from './cadence.js';
import { authStore, visibleInterval } from '$lib/stores';
import { fetchFirmNavPublic, fetchMyNav, fetchNavByAccount, fetchNavHistory } from '$lib/api';
import { positionsStore } from '$lib/data/marketDataStores.svelte.js';
import { portfolioStore } from '$lib/data/portfolioStore.svelte.js';
import { createNavResource, emptyNavSlice, fetchInvestorPortal } from '$lib/data/navResource.js';
import { firmDayPnlOf, navDayPct } from '$lib/data/nav.js';

const POLL_MS = POLL_MINUTE_MS;

const _firm = $state(emptyNavSlice());
const _mine = $state(emptyNavSlice());
const _byAccount = $state(emptyNavSlice());
const _history = $state(emptyNavSlice());
const _investor = $state(emptyNavSlice());

const _res = {
  firm: createNavResource(_firm, () => fetchFirmNavPublic()),
  mine: createNavResource(_mine, () => fetchMyNav()),
  byAccount: createNavResource(_byAccount, () => fetchNavByAccount()),
  history: createNavResource(_history, (opts) => fetchNavHistory(opts), { share: false }),
  investor: createNavResource(_investor, (token) => fetchInvestorPortal(token)),
};

// Per-identity slices are dropped on every token change (sign-in does not reload).
let _role = $state('');
let _token = /** @type {string|null|undefined} */ (undefined);
authStore.subscribe((a) => {
  const token = a?.token ?? null;
  if (_token !== undefined && token !== _token) {
    _res.mine.clear();
    _res.byAccount.clear();
    _res.history.clear();
    // A swap to another identity (impersonation) does not reload: refill the watched slice now, not at the next poll.
    if (token) queueMicrotask(() => { if (_watchers.mine?.refs) navStore.loadMine(); });
  }
  _token = token;
  _role = a?.user?.role ?? '';
});

/** @type {Record<string, { refs: number, stop: () => void }>} */
const _watchers = {};

export const navStore = {
  get firm() { return _firm.value; },
  get firmError() { return _firm.error; },
  get mine() { return _mine.value; },
  get mineError() { return _mine.error; },
  get byAccount() { return _byAccount.value; },
  get history() { return /** @type {any[]} */ (_history.value?.rows ?? []); },
  get investor() { return _investor.value; },
  get investorError() { return _investor.error; },

  /** @returns {number|null} */
  get dayPnl() {
    return firmDayPnlOf({
      role: _role,
      nonLive: !!positionsStore.meta?.nonLiveMode,
      positions: portfolioStore.positions.total.day_pnl,
      holdings: portfolioStore.holdings.total,
      server: _firm.value?.firm_day_pnl,
    });
  },
  /** Day P&L over firm NAV, percent. */
  get dayPct() { return navDayPct(this.dayPnl, _firm.value?.firm_nav); },

  loadFirm: () => _res.firm.load(),
  loadMine: () => _res.mine.load(),
  loadByAccount: () => _res.byAccount.load(),
  /** @param {{ days: number, signal?: AbortSignal }} opts */
  loadHistory: (opts) => _res.history.load(String(opts.days), opts),
  /** @param {string} token */
  loadInvestor: (token) => _res.investor.load(token, token),

  /**
   * Keep a slice polled while something is mounted on it; one timer per slice.
   * @param {'firm'|'mine'} name
   * @returns {() => void} teardown
   */
  watch(name) {
    let w = _watchers[name];
    if (!w) {
      const tick = () => _res[name].load().catch(() => {});
      tick();
      w = _watchers[name] = { refs: 0, stop: visibleInterval(tick, POLL_MS) };
    } else {
      _res[name].load().catch(() => {});
    }
    w.refs += 1;
    const mine = w;
    let done = false;
    return () => {
      if (done) return;
      done = true;
      mine.refs -= 1;
      if (mine.refs > 0) return;
      mine.stop();
      delete _watchers[name];
    };
  },
};
