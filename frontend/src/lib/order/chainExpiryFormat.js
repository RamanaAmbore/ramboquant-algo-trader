// Human-readable expiry label for the chain picker. Input is YYYY-MM-DD;
// output is e.g. "26 Jun 2026 (Thu)" so the operator can scan the date at a
// glance instead of parsing ISO. Pure; extracted verbatim from
// OptionChainTab.svelte.
export function humanExpiry(/** @type {string} */ iso) {
  if (!iso) return '';
  try {
    const d = new Date(iso + 'T00:00:00Z');
    if (Number.isNaN(d.getTime())) return iso;
    const day = d.getUTCDate();
    const mon = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][d.getUTCMonth()];
    const yr  = d.getUTCFullYear();
    const dow = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'][d.getUTCDay()];
    return `${day} ${mon} ${yr} (${dow})`;
  } catch { return iso; }
}
