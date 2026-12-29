/**
 * candidateRowComposition.js — pure composition for the derivatives
 * Legs/Candidates grid's `displayedCandidates` (column-sort plan,
 * Section E; widened to a 3-mode contract in 2026-11 when the
 * 2-option Legs/Exp-Close AlgoTabs strip became a 3-option
 * Legs/Paired/Exp Close dropdown). Pulled out of +page.svelte's own
 * `$derived.by` so the exact composition order can be exercised
 * directly by Vitest, rather than by a hand-mirrored copy.
 *
 * CRITICAL invariant (CLAUDE.md documents two prior live incidents from
 * corrupting this exact pair-group ordering): `mode` selects exactly
 * ONE of three behaviors, and nothing outside that selection may change
 * between modes.
 *
 *   mode === 'expiry' — early-return bypass, unchanged: `rows` (already
 *     carrying `_band`-tagged expiry rows) is returned as-is after the
 *     `_ord` stamp, with no sort and no draft reshuffle. Column sort is
 *     never consulted on this mode (the Exp Close tab's own band/theta
 *     ordering would be corrupted by it).
 *
 *   mode === 'paired' — rows arrive grouped by the server close plan's
 *     pairs (`planToPairedRows`, expiryClosePlan.js, #179) and keep that
 *     order; an active column sort replaces it via `applyColumnSort`.
 *
 *   mode === 'legs' — the new unpaired, account-grouped view: when no
 *     explicit column sort is active, `sortRowsByAccountOnly` runs at
 *     the identical structural point `sortRowsByPairGroup` occupies for
 *     'paired'. An active column sort replaces it the same way.
 *
 *     'legs' ALSO runs `consolidateLotSplitPieces` (lotPairSplit.js)
 *     BEFORE either sort path, one row per account+symbol, and puts
 *     draft rows last.
 */

import { sortRowsByAccountOnly } from './pairGroupSort.js';
import { applyColumnSort } from './columnSort.js';
import { consolidateLotSplitPieces } from './lotPairSplit.js';

/**
 * @param {any[]} rows - already filtered (holdings toggle, text filter)
 * @param {{
 *   mode: 'legs' | 'paired' | 'expiry',
 *   sortState: import('./columnSort.js').SortState | null | undefined,
 *   columnSpecs: Record<string, import('./columnSort.js').ColumnSpec>,
 *   orderMap?: Record<string, number>,
 * }} opts
 * @returns {any[]}
 */
export function composeDisplayedCandidates(rows, { mode, sortState, columnSpecs, orderMap }) {
  // Stamp BEFORE any sort — stable key material for the {#each} fallback
  // key (see +page.svelte's own comment at the call site). Applies to
  // ALL three modes since the {#each} below is shared.
  rows = rows.map((r, i) => ({ ...r, _ord: i }));

  if (mode === 'expiry') return rows;

  // Paired rows arrive already grouped from the server plan's pairs
  // (`planToPairedRows`); only an explicit column sort reorders them.
  if (mode === 'paired') {
    return !sortState || sortState.direction == null ? rows : applyColumnSort(rows, sortState, columnSpecs);
  }

  // 'legs': collapse lot-waterfall-split pieces back to one row per
  // account+symbol BEFORE either sort path.
  rows = consolidateLotSplitPieces(rows);

  if (!sortState || sortState.direction == null) {
    rows = sortRowsByAccountOnly(rows, orderMap);
  } else {
    rows = applyColumnSort(rows, sortState, columnSpecs);
  }

  // Draft rows (payoff store, display-only) sort to the BOTTOM of the
  // Legs grid, below every real position — 2026-10 operator design
  // decision. Array.filter preserves relative order, so this is a pure
  // reshuffle — each group keeps its own existing order from whichever
  // sort ran above. Unconditional regardless of sort state, and
  // unconditional across both the 'legs' and 'paired' modes.
  return rows.filter((c) => c.source !== 'draft').concat(rows.filter((c) => c.source === 'draft'));
}
