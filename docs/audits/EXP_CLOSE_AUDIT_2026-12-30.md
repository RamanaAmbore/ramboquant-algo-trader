# Exp Close audit, 2026-12-30

Scope: every row of the Exp Close view and the close plan that feeds it
(`GET /api/expiry/close-plan`), checked against live positions for the GOLDM
expiry of 29 December and the GOLD option expiry of 31 December. Quantities
below are illustrative, not the book.

## Mistakes found

| # | Mistake | State |
|---|---|---|
| 1 | The plan returned `lots` equal to units for MCX (Kite's instrument record says lot size 1). Split rows and rows with no joined position showed 100 lots for 1 GOLD lot. | Fixed: contract size from the position frame |
| 2 | A future used only in part showed the used quantity with the lots and P&L of the whole position. | Fixed |
| 3 | A leg split into a netted row and a close row carried the whole position's P&L, Day P&L baseline and Exp P&L on both rows, so totals counted it twice. | Fixed: each row carries its share |
| 4 | When the Legs grid held a position as lot pieces, the Exp Close row joined only the first piece (part of the P&L and lots). | Fixed: pieces are consolidated first |
| 5 | The preview listed an expired contract as a live leg, netted it and could mark it "to close". | Fixed: not listed (before today, or today after the close) |
| 6 | The preview priced every expiry off today's front-month future, also expiries that devolve into a later one. | Fixed: each expiry is priced as on its own day |
| 7 | HELD close orders stayed HELD after the position was closed, netted or reversed. | Fixed during the close window: withdrawn or cut on each cycle fire. Not fixed for rows of already expired contracts: cancel them on /orders |
| 9 | A close sent again for a filled leg was placed as a new position. | Fixed: refused with 409 (F&O). Not covered: a repeat while the first is unfilled, basket orders |
| 10 | A fill with no broker postback refreshed no server cache until a later read. | Fixed: chase and truth-reconcile fills announce themselves |
| 11 | After a fill the plan re-polled only every 30 seconds. | Fixed: reloads on a quantity change. Remaining lag: the positions read, up to several seconds |
| 8 | With an expiry filter, a future that offsets nothing and expires on another date is not listed. | Not changed: behaviour of the filter since #146 |

## Rule for the grid

Only positions open in the broker book are listed, per account. A leg the book
does not hold is not listed; a plan older than the book shows the book quantity
marked "re-planning" with no close; accounts whose book was not read are named
and not listed.

## Checked and correct

- A long put that is partly offset by a short future closes only the residual.
  Shape: a deep short put takes 2 of 6 future lots, the second put (15 lots)
  takes the other 4 and 11 close. The staged order uses the residual.
  The log line only names fully netted legs, so a partial netting is not
  visible in the log. This depends on `algo.expiry_ntm_buffer_pct` being 0.1:
  at the 2.0 code default a put 1.6 percent in the money reads NTM, is netted
  with nothing and closes in full.
- A near-the-money call is excluded from netting by rule, so it closes in full.
  The same call can be netted earlier in the day and listed for close later,
  when the underlying moves near its strike.
- GOLD 31 December: the in-the-money short put nets an equal part of the
  in-the-money short call; the rest of the call and the other account's put
  close. The short future is left unused (using it on the put would leave more
  calls to close). A call just out of the money is not closed because the
  configured ITM buffer (`expiry.itm_buffer_pct`) is 0.1 percent, narrower
  than the 0.5 default: check this setting before the close.
- Zero-quantity legs are excluded; netting is per account, underlying and
  expiry.

## Not verified

- NFO: no option positions were held.
- The fixes were not run against a deployed server.
