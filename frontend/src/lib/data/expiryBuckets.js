/**
 * Buckets and pair labels of the Exp Close and Paired grids (#179). A bucket
 * belongs to a whole pair group, so a pair is never split across headings.
 */

export const BUCKET_LABEL = {
  close: 'To close', netted: 'Netted', otm: 'OTM', fut: 'Futures', unknown: 'Not known',
};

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
