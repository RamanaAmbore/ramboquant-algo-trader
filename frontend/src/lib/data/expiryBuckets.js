/**
 * Buckets and pair labels of the Exp Close and Paired grids (#179). A bucket
 * belongs to a whole pair group, so a pair is never split across headings.
 */

export const BUCKET_LABEL = {
  close: 'To close', netted: 'Netted', otm: 'OTM', fut: 'Futures', unknown: 'Not known',
};

/** Short line beside each heading. */
export const BUCKET_HINT = {
  close: 'action required before expiry',
  netted: 'broker nets at settlement — no action needed',
  otm: 'no close needed — monitor only',
  fut: 'no paired option — not closed by the expiry plan',
  unknown: 'not classified — check before expiry',
};

const CLOSE_HELP = {
  commodity: 'Unhedged ITM commodity position — no offsetting leg to net against. Close manually before expiry; otherwise it settles at expiry pricing.',
  equity: 'ITM equity option — physical settlement risk. Close manually before expiry to avoid a delivery obligation.',
};

const BUCKET_HELP = {
  netted: 'MCX ITM positions that offset each other (opposite-side legs of comparable value) — the broker nets these automatically at settlement. No manual action needed.',
  otm: 'Option outside the close rules (OTM, ATM or NTM) — no close needed. The backend close plan decides.',
  fut: 'A future with no option paired against it. The expiry close plan does not close futures.',
  unknown: 'The close plan does not know what this position needs: its price is unknown, its quantity changed since the plan was made, or it is not in the plan. Check it yourself.',
};

/**
 * Popup text of a heading. "To close" differs for commodity and equity.
 * @param {string} bucket
 * @param {any[]} rows rows under the heading
 */
export function bucketHelp(bucket, rows) {
  if (bucket !== 'close') return BUCKET_HELP[bucket] || '';
  const segments = [...new Set(rows.filter((r) => r._toCloseQty).map((r) => r._segment))].sort();
  return segments.map((s) => CLOSE_HELP[s]).filter(Boolean).join(' ');
}

/**
 * Popup text of a C or N label: what the id means, then the plan's reason.
 * @param {string} id 'C1' or 'N1'
 * @param {string} [reason]
 */
export function labelHelp(id, reason = '') {
  const what = id.startsWith('C')
    ? 'sequential id for positions that need manual close action before expiry.'
    : 'this position is netted against its paired opposite leg.';
  return `${id} — ${what} ${reason || ''}`.trim();
}

const BUCKET_ORDER = Object.keys(BUCKET_LABEL);

/**
 * Bucket of one group (a pair, or a single unpaired row). A row the plan does
 * not know (stale, unknown moneyness, outside the plan) puts its group in
 * "Not known": it is never shown as OTM.
 * @param {any[]} group
 * @returns {keyof typeof BUCKET_LABEL}
 */
export function bucketOf(group) {
  if (group.some((r) => r._unknown)) return 'unknown';
  if (group.some((r) => r._toCloseQty)) return 'close';
  if (group[0]._pairKey) return 'netted';
  return group[0].kind === 'fut' ? 'fut' : 'otm';
}

/** Sort rank of a group's bucket. @param {any[]} group */
export const bucketRank = (group) => BUCKET_ORDER.indexOf(bucketOf(group));

/**
 * Stamp `_bucket`, `_closeId` (C1.. on each row that needs closing) and
 * `_netId` (N1.. on every leg of a netted pair) on ordered groups.
 * @param {any[][]} groups in display order
 * @returns {any[]} the rows, in the same order
 */
export function labelGroups(groups) {
  let closeN = 0;
  let netN = 0;
  for (const group of groups) {
    const bucket = bucketOf(group);
    const known = bucket !== 'unknown';
    const netId = known && group[0]._pairKey ? `N${++netN}` : null;
    for (const r of group) {
      r._bucket = bucket;
      r._netId = netId;
      r._closeId = known && r._toCloseQty ? `C${++closeN}` : null;
    }
  }
  return groups.flat();
}

/**
 * Heading to draw above each row ('' for none). None while a column sort is
 * active, because the buckets are then interleaved.
 * @param {any[]} rows displayed rows
 * @param {boolean} show
 * @returns {string[]}
 */
export function bucketHeads(rows, show) {
  return rows.map((r, i) => (show && r._bucket && r._bucket !== rows[i - 1]?._bucket ? r._bucket : ''));
}
