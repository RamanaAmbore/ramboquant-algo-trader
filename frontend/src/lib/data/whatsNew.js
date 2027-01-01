// whatsNew.js - the dated "What's new" strip on the algo About page (/showcase).
// Newest first. Every entry carries the commit that shipped it (`ref`), so a
// claim here can always be checked with `git show <ref>`. Only add facts a
// commit or reference doc proves; whatsNew.test.js pins ordering and shape and
// backend/tests/test_about_pointers.py checks each ref exists in git.

/** @type {Array<{date: string, title: string, body: string, ref: string}>} */
export const WHATS_NEW = [
  {
    date: '2026-12-17',
    title: 'Partial-close ticket seeds one leg',
    body: 'Closing part of a position opens the order ticket on exactly one account and product leg, never the merged multi-product total, and the lot count is floored, not rounded.',
    ref: '87b915f77',
  },
  {
    date: '2026-12-16',
    title: 'Day Mdl P&L lifecycle rework',
    body: 'Model Day P&L is now actual plus the open-quantity model correction, and handles futures, flat, flip, partial-close and reopen. NavStrip, the breakdown, Market Pulse, Legs and Payoff aggregate it per lifecycle and mark gaps instead of hiding them.',
    ref: '0ccc5ae85',
  },
  {
    date: '2026-12-16',
    title: 'Margin estimates never block placement',
    body: 'A margin estimate is now an advisory shown on the ticket; the broker decides. A setting (preflight.margin_blocks_placement) restores the hard gate.',
    ref: '59a6229d4',
  },
  {
    date: '2026-12-16',
    title: 'Resilient Market Update',
    body: 'A provider chain with an optional backup provider, a deterministic auto-generated digest as the last resort, and status, age and generator fields on the API so the page says what it is showing.',
    ref: '7d577be2c',
  },
  {
    date: '2026-12-16',
    title: 'Closed-position rows show real values',
    body: 'Closed position rows carry the real entry average, P&L and change percentages on their own basis, and Exp P&L and TOTAL include them.',
    ref: '20dc4b750',
  },
  {
    date: '2026-12-16',
    title: 'Broker P&L back-fill hardening',
    body: 'Console and ledger back-fill catches up across month boundaries, a narrowed run never advances its marker, an empty ledger never deletes rows, and only one instance runs at a time.',
    ref: 'c0df4b4c9',
  },
];
