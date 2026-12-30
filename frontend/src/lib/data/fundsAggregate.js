/**
 * fundsAggregate.js — pure cross-account funds aggregation helpers.
 *
 * Hoisted out of portfolioStore.svelte.js's `_marginAvail` / `_marginTotal`
 * / `_liveCashTotal` `$derived.by` bodies into plain (no Svelte runes)
 * functions so Vitest can import and exercise the REAL shipped logic
 * directly — portfolioStore.svelte.js itself can't be imported under
 * Vitest (top-level `$derived.by` calls require the svelte-compiler
 * plugin, which isn't registered in vitest.config.js; see that file's
 * existing `?raw` source-grep tests for the established workaround).
 *
 * Real-money fix (2026-09, NavStrip "₹0 margin for an extended period,
 * then jumps to correct value" incident): the PREVIOUS design froze the
 * ENTIRE cross-account total to a remembered scalar (`_lastMarginAvail`
 * et al.) the moment ANY single account went degraded (backend-tagged
 * `stale_accounts` substitution — common, e.g. one flaky Dhan/Groww
 * account). On a fresh page load / hard refresh, that remembered scalar
 * resets to 0 — if the first poll(s) after reset happened to land while
 * degraded (very plausible), the getter returned 0 and KEPT returning 0
 * on every subsequent degraded poll, because the scalar never got a
 * chance to update to a real value. Meanwhile the real, correct numbers
 * for every HEALTHY account (including the operator's actual capital)
 * were sitting right there in `fundRows`, held hostage by one flaky
 * account.
 *
 * Fixed design: SUM every row actually present in `fundRows` on every
 * read, including stale/degraded accounts — the backend already
 * substitutes each stale account's own last-known-good values before
 * any masking is applied (`_stale_substitute_frame` in
 * `backend/brokers/broker_apis.py`), so a stale account's row already
 * carries a genuine number whenever a prior successful fetch exists.
 * These helpers never exclude a stale account from the total and never
 * freeze the whole cross-account sum to a stale scalar — only individual
 * missing/malformed fields fall back to 0 (missing-vs-zero convention,
 * see CLAUDE.md's "Alert evaluation and latching" section: a genuinely
 * absent numeric field is `0` here by construction of `Number(x || 0)`,
 * which is the existing, unchanged convention for these three sums).
 *
 * `null` is returned ONLY when `fundRows` itself is null/empty — i.e. no
 * successful poll has EVER landed for this store. That is a genuinely
 * UNKNOWN state (never contact the broker yet), distinct from a
 * confirmed real 0 (e.g. an account with literally no margin). Callers
 * (PositionStrip's M/C pills) must render this as `—`, not `₹0` — see
 * `fmtMoney`'s explicit null guard in PositionStrip.svelte.
 */

/** @param {any} v */
function _isNum(v) {
  return typeof v === 'number' && Number.isFinite(v);
}

/** @param {any} f */
function _isTotalRow(f) {
  return String(f?.account || '').toUpperCase() === 'TOTAL';
}

/**
 * The backend's TOTAL row in a /funds payload's `rows`, or null (#76).
 * @param {any[] | null | undefined} payloadRows
 * @returns {any | null}
 */
export function fundsTotalOf(payloadRows) {
  return payloadRows?.find(_isTotalRow) ?? null;
}

/**
 * The backend TOTAL row when it describes the account scope on screen, i.e.
 * every funds row's account is in `accounts`. A narrower filter has no backend
 * total, so the caller sums its own rows.
 * @param {any | null} total
 * @param {any[] | null | undefined} fundRows
 * @param {string[]} accounts
 * @returns {any | null}
 */
export function totalForScope(total, fundRows, accounts) {
  if (!total || !fundRows?.length) return null;
  const scope = new Set(accounts);
  return fundRows.every((f) => _isTotalRow(f) || scope.has(String(f?.account))) ? total : null;
}

/**
 * All-accounts funds figures as one row (OrderTicket's no-account pill): the
 * backend TOTAL row, or a sum of `fundRows` while no TOTAL has been received
 * (cold start from the disk cache). The backend never marks TOTAL stale, so
 * `account_stale` always comes from the per-account rows.
 * @param {any[]} fundRows
 * @param {any | null} [total]
 */
export function crossAccountFunds(fundRows, total = null) {
  const rows = fundRows.filter((f) => !_isTotalRow(f));
  const pick = (/** @type {string} */ k) => total
    ? Number(total[k] || 0)
    : rows.reduce((s, f) => s + Number(f?.[k] || 0), 0);
  return {
    account: 'TOTAL',
    cash: pick('cash'), avail_margin: pick('avail_margin'), used_margin: pick('used_margin'),
    collateral: pick('collateral'), live_cash: pick('live_cash'),
    account_stale: rows.some((f) => f?.account_stale === true),
  };
}

/**
 * All-accounts avail_margin: the backend TOTAL row's, else Σ over `fundRows`.
 * @param {any[] | null | undefined} fundRows
 * @param {any | null} [total]
 * @returns {number | null} null when fundRows is null/empty (no poll yet)
 */
export function sumMarginAvail(fundRows, total = null) {
  if (!fundRows?.length) return null;
  if (_isNum(total?.avail_margin)) return total.avail_margin;
  let s = 0;
  for (const f of fundRows) {
    if (_isTotalRow(f)) continue;
    s += Number(f?.avail_margin || 0);
  }
  return s;
}

/**
 * All-accounts margin capacity (deployable + already-blocked): the backend
 * TOTAL row's `total_margin`, else Σ (used_margin + avail_margin) over `fundRows`.
 * @param {any[] | null | undefined} fundRows
 * @param {any | null} [total]
 * @returns {number | null} null when fundRows is null/empty (no poll yet)
 */
export function sumMarginTotal(fundRows, total = null) {
  if (!fundRows?.length) return null;
  if (total) return fundsRowTotalMargin(total);
  let s = 0;
  for (const f of fundRows) {
    if (_isTotalRow(f)) continue;
    s += Number(f?.used_margin || 0);
    s += Number(f?.avail_margin || 0);
  }
  return s;
}

/**
 * Live cash for a SINGLE funds row — live_cash, falling back to `cash`
 * only when live_cash is exactly 0/unset. Mirrors Kite's `avail.cash`
 * (direct funds only, NOT `avail.live_balance` which also includes
 * collateral).
 *
 * This is the one canonical per-row rule `sumLiveCashTotal` below sums
 * across every account (2026-12 Wave 2 Fix 8 consolidation) — exported
 * separately so a PER-ACCOUNT consumer (NavBreakdown's M/C slot
 * breakdown, portfolioStore.svelte.js's `_fundsAgg.byAccount`) reads the
 * identical rule instead of each hand-copying it. Before this fix,
 * `portfolioStore.svelte.js` independently used `live_cash ?? cash ?? 0`
 * (a DIFFERENT rule — a genuine `0` live_cash never fell back to `cash`
 * under `??`, unlike this `!== 0` rule), while NavBreakdown.svelte had
 * its own third, textually-identical-but-separately-maintained copy of
 * this exact `!== 0` rule.
 *
 * @param {any} f
 * @returns {number}
 */
export function liveCashOf(f) {
  const lc = Number(f?.live_cash ?? 0);
  return lc !== 0 ? lc : Number(f?.cash || 0);
}

/**
 * Σ live_cash (falling back to `cash` when live_cash is 0/unset) across
 * every non-TOTAL row. Mirrors Kite's `avail.cash` (direct funds only,
 * NOT `avail.live_balance` which also includes collateral).
 * @param {any[] | null | undefined} fundRows
 * @returns {number | null} null when fundRows is null/empty (no poll yet)
 */
export function sumLiveCashTotal(fundRows) {
  if (!fundRows?.length) return null;
  let s = 0;
  for (const f of fundRows) {
    if (_isTotalRow(f)) continue;
    s += liveCashOf(f);
  }
  return s;
}

/**
 * Margin utilisation percentage (0-100 SCALE, NOT a 0-1 fraction) for a
 * single funds row — `used_margin / (used_margin + avail_margin) × 100`.
 * Accepts either a real funds row or a synthetic `{avail_margin,
 * used_margin}` aggregate (e.g. a TOTAL row's own pre-summed legs), so
 * one function covers both the per-account and the cross-account total
 * case — callers just pass the already-summed legs for the total.
 *
 * Returns `0` (not null) when total margin capacity is non-positive — a
 * confirmed-zero-capacity account has a confirmed 0% utilisation; this
 * matches the existing convention already shipped in
 * `portfolioStore.svelte.js`'s `_fundsAgg`.
 *
 * 2026-12 Wave 2 Fix 9 consolidation: before this, `NavBreakdown.svelte`
 * and `dashboard/+page.svelte` each independently computed a 0-1
 * FRACTION under the identical field name `utilPct`/`util_pct`, neither
 * reading `portfolioStore.svelte.js`'s own `_fundsAgg.utilPct`, which is
 * ×100. NavBreakdown's grid column rendered that 0-1 fraction through
 * `agPctFmt`/`pctFmt` — which does no internal ×100 scaling of its own —
 * so a genuine 42% utilisation rendered as the literal text "0.42%" on
 * screen. Switching every caller to this one ×100 helper fixes that
 * display bug as a side effect of the consolidation.
 *
 * @param {{avail_margin?: number|null, used_margin?: number|null, util_pct?: number|null, util_pct_or_null?: number|null}} f
 * @returns {number}
 */
export function fundsRowUtilPct(f) {
  // #76: the backend /funds payload carries util_pct; derive only when absent (older/cached payload, synthetic aggregate).
  if (_isNum(f?.util_pct)) return f.util_pct;
  const avail = Number(f?.avail_margin || 0);
  const used  = Number(f?.used_margin  || 0);
  const total = used + avail;
  return total > 0 ? (used / total) * 100 : 0;
}

/**
 * Same ×100 utilisation as `fundsRowUtilPct`, but `null` (grid renders "—") when the row has no positive
 * margin capacity, for grids that show an unknown rather than a confirmed 0% (PerformancePage funds grid).
 * One formula, two empty-capacity conventions; no caller re-derives used / (used + avail).
 * @param {{avail_margin?: number|null, used_margin?: number|null, util_pct?: number|null, util_pct_or_null?: number|null}} f
 * @returns {number|null}
 */
export function fundsRowUtilPctOrNull(f) {
  // #76: payload util_pct_or_null (null is a real value: empty capacity); derive only when the key is absent.
  if (f && 'util_pct_or_null' in f && (f.util_pct_or_null === null || _isNum(f.util_pct_or_null))) return f.util_pct_or_null;
  const total = Number(f?.used_margin || 0) + Number(f?.avail_margin || 0);
  return total > 0 ? fundsRowUtilPct(f) : null;
}

/**
 * used_margin + avail_margin for one row: the payload `total_margin` (#76) when present, else derived.
 * @param {{avail_margin?: number|null, used_margin?: number|null, total_margin?: number|null}} f
 * @returns {number}
 */
export function fundsRowTotalMargin(f) {
  if (_isNum(f?.total_margin)) return f.total_margin;
  return Number(f?.used_margin || 0) + Number(f?.avail_margin || 0);
}

/**
 * @typedef {{cash: number, live_cash: number, avail_margin: number, used_margin: number,
 *            collateral: number, totalMargin: number, utilPct: number, account_stale: boolean}} FundsEntry
 */

/**
 * THE funds element (issue 187): one entry per account plus the total, published as
 * `portfolioStore.funds`. `cash` is `liveCashOf` (`live_cash` is the same figure,
 * kept for existing readers). Total margins come from the backend TOTAL row when
 * present, else the sum of the rows; a stale account is still summed and flags
 * the total stale.
 *
 * @param {any[] | null | undefined} fundRows
 * @param {any | null} [backendTotal]
 * @returns {{total: FundsEntry, byAccount: Record<string, FundsEntry>} | null}
 *   null when no funds poll has ever landed (unknown, not 0)
 */
export function buildFunds(fundRows, backendTotal = null) {
  if (!fundRows?.length) return null;
  const byAccount = /** @type {Record<string, FundsEntry>} */ ({});
  let used = 0, collateral = 0, stale = false;
  for (const f of fundRows) {
    const acct = String(f?.account || '').toUpperCase();
    if (!acct || acct === 'TOTAL') continue;
    const cash = liveCashOf(f);
    const e = {
      cash, live_cash: cash,
      avail_margin: Number(f?.avail_margin ?? 0),
      used_margin:  Number(f?.used_margin  ?? 0),
      collateral:   Number(f?.collateral   ?? 0),
      totalMargin:  fundsRowTotalMargin(f),
      utilPct:      fundsRowUtilPct(f),
      account_stale: f?.account_stale === true,
    };
    byAccount[acct] = e;
    used += e.used_margin;
    collateral += e.collateral;
    stale = stale || e.account_stale;
  }
  const bt = backendTotal;
  const cash = sumLiveCashTotal(fundRows) ?? 0;
  const avail_margin = sumMarginAvail(fundRows, bt) ?? 0;
  const used_margin = bt?.used_margin != null ? Number(bt.used_margin) : used;
  const total = {
    cash, live_cash: cash, avail_margin, used_margin,
    collateral: bt?.collateral != null ? Number(bt.collateral) : collateral,
    totalMargin: sumMarginTotal(fundRows, bt) ?? 0,
    utilPct: fundsRowUtilPct({ avail_margin, used_margin, util_pct: bt?.util_pct }),
    account_stale: stale,
  };
  return { total, byAccount };
}

/**
 * The entry for one account, or for 'TOTAL'; null when not loaded / not found.
 * @param {{total: any, byAccount: Record<string, any>} | null | undefined} funds
 * @param {string | null | undefined} account
 */
export function fundsFor(funds, account) {
  const acct = String(account || '').toUpperCase();
  if (!funds || !acct) return null;
  return (acct === 'TOTAL' ? funds.total : funds.byAccount?.[acct]) ?? null;
}
