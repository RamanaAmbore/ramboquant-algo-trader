# Order ticket, basket, chase, holds, lot/contract guards

Moved verbatim from CLAUDE.md on 2026-12-15 (see CLAUDE.md "Reference index"). Read when working on this area.

**Position-refresh immediacy (2026-09)** — Post-fill position polls (`_positions_refresh_after_fill`, `orders.py`) pass `force_refresh=True` on every attempt, since the 30s-TTL cache otherwise re-serves the stale read. The ticket-success path (`_opp_live_handle_success`, `orders_place.py`) also schedules that poll, scoped to Dhan and Groww via `_broker_id_for()`; Kite is excluded because its own postback already triggers it promptly.
Full incident history: CLAUDE_HISTORY.md.

Rule (#192): basket, agent modify and agent cancel share the ticket's guards. Basket: rejection breaker and strategy capacity cap per leg (`orders_leg_checks.py`), verified close intent stored on the row, close legs for one position checked together before anything is placed, unbacked close claims on options confirmed as openings (as the ticket does). Agent modify and the manual modify are cancel plus new order (#227, below). An agent modifies or cancels only its own orders, cancel-all included. Agent cancel and cancel-all kill the chase by row id (`actions_live_chase_stop.py`), so a replacement order cannot survive. A new per-order guard goes in `orders_leg_checks.py`, not in one route. The lot caps are one rule (`lot_cap_breached`) for ticket, basket and modify, and a confirmed lot size of 1 is capped like any other. The strategy capacity cap is summed over every leg of a basket request. A modify that raises a live order's unfilled size or its price is checked (`modify_refusal`, manual and agent). Sizes are compared unfilled against unfilled (`open_sizes`): a modify sets the total of the resting order, so what stays open is the new quantity less that order's own fill (`resting_fill`, read from the broker). A close is exempt only when a position read now backs all of it; a read with no such row is zero, not unknown. The strategy cap counts the order's own unfilled quantity, equity included. A basket leg verified as a close is not capped, and a failed leg gives back its reservation unless the order may be live. A manual cancel that stopped a chase persists the kill intent. A manual cancel of an id the chase has replaced stops the chase first and cancels the current order (`resolve_replaced_cancel`). Parity is tested side by side in `test_order_path_gaps_192.py`. An unknown F&O lot size is 0, never 1 (#72).

Rule (#224): a loss stop or expiry close may clear a profit-booking order on the same contract; nothing else is ever taken over (`order_takeover.py`). The class is `agents.order_class` (`loss_stop`, `expiry_close`, `profit_booking`), set by the seed or by an admin in the database, never read from a slug. Clearable: a take-profit child or a `profit_booking` agent's close, HELD or OPEN, on the same side, and only when every holder qualifies. Steps, under `position_lock`: nothing is cancelled unless the close could be placed and the position is readable; HELD is cancelled in the database under the row lock; a working order gets the kill intent, its chase is ended, the broker confirms CANCELLED (`order_stop.py`); the position is re-read and only what remains is placed. Unconfirmed, filled meanwhile or unreadable places nothing and alerts. The cleared row carries `[TAKEN-OVER]`, and the profit agent does not stage that contract again that day. Audit action `AGENT_ORDER_TAKEOVER`. Ending the old row and inserting the new one are separate commits. The release of a held row never takes over.

Rule (#224, prerequisites for the unique claim index): the position check reads the database only. A CANCEL_FAILED row holds its contract until `cancel_failed_reconciler.py` (15s, no broker read when there is no such row, per-row wait doubling to 600s, one alert on the second miss) confirms the end. A broker answer applies only to the id it was read for (`OrderTruth.order_id`). A no-id CANCEL_FAILED row's grace starts at `ended_at`, and a tag is reported absent only from a freshly read order book. A chased row is written with `next_attempt_at` (restart recovery); a row that will not be chased must not have it; a chase refused before placing ends its row. `algo_orders.ended_at` is stamped by an ORM listener on any write that ends a row or adds a late fill (a Core `update()` bypasses it). Chase-close reads held contracts once per batch to skip preflight, and still checks under the lock before inserting; loss stop and expiry close are never skipped. The session-end sweep (`order_tail_sweep.py`) settles only on a confirmed broker answer, never a row with no id or a replaced id, and leaves a queued AMO order alone. A modify whose row write fails keeps `[MODIFY-PENDING]`, and no non-fill answer may end that row (`replacement_unwritten`, #228).

Rule (#227): modify never amends at the broker (`order_replace.py`, agent action and route). All checks run first (preflight, lot and capacity caps, exchange open, closing quantity capped at the live position); then cancel, broker-confirmed, and one new order for the unfilled quantity on the same row with the tag `rq-<row id>`. It is not chased afterwards and it returns a new order id. A refusal by the broker ends the row ("nothing is working"); any other place error leaves the row CANCEL_FAILED with no order id, holding the contract until checked. Tag recovery never adopts a replaced id, and its grace period runs from the replacement. Fills are counted from the snapshot the new size was computed on. A detached chase write for a replaced order id is ignored (`chase_terminal._is_stale_terminal`). Only `regular` and `amo` orders are replaced (the new one is `amo` only while the market is closed); other varieties are refused before the cancel. An unconfirmed modify alerts, and a modify that never ended alerts at startup (`[MODIFY-PENDING]` in front of `detail` from before the cancel); if its cancel was confirmed the row is held as CANCEL_FAILED. The rejection breaker is not applied.

Rule (#211): a filled quantity reaches the strategy lot ledger exactly once, through `orders_partial_fill.book_row_fill` only. `algo_orders.ledger_booked_qty` / `ledger_booked_value` are advanced in the same transaction as the lot. A row books when it ends (FILLED: `quantity`; CANCELLED, UNFILLED, REJECTED: `filled_quantity`), never while OPEN, HELD or CANCEL_FAILED; a later fill books only the difference. The order-poll sweep books any ended row the ledger is behind on. The broker's fill count covers its current order only, so a chased row's total is derived from that order's size. Lots missed before the counter existed are not rebuilt. Fill totals are never inferred from order sizes: a row's total is the largest of the recorded count, the broker's count for one order, and the sum over its recorded order ids; when that may be short, it under-counts and alerts. A fill still in lots (MCX lot size not loaded) is unavailable.

**Rolling back past #211 and redeploying.** Code without the counter books lots but does not advance it, so the sweep would book them again. Before starting the new code again, with the API stopped, run `UPDATE algo_orders SET ledger_booked_qty = NULL, ledger_booked_close = NULL;` so the startup backfill marks every ended order as booked again. Orders that were waiting for a retried booking are marked too, so compare their lots by hand.

Rule (#198): every live placement calls `fill_baseline.note_before_order(account, symbol)` first (chase: inside `_ch_seed_pre_fill_net_qty`; direct ticket: before `place_order`; basket: one read per account group, ahead of its legs, at order priority). The post-fill poll confirms on noted + filled quantity. A failed or stale read is unknown, never 0, and the read is capped at 1.5 s so it never holds an order. Without a noted figure (external order, restart, take-profit row) the poll reads its own.

**Account pre-selector freeze — reactive stale-read in order modal (2026-09-28, commit ed3938db)** — The order modal's account
pre-selector (`PageHeaderActions.svelte:_effectiveAccount`) read `localStorage` through a non-reactive `resolveAccount()` ([frontend/src/lib/data/accounts.js](../../frontend/src/lib/data/accounts.js))
inside `$derived`, so it froze at its first value. It now reads the reactive `recentAccountStore` / `defaultAccountStore`.
Invariant: never call a function that reads `localStorage`/a non-store singleton from inside `$derived`/`$effect` — bridge through a real Svelte store (or `$state`) so the dependency is tracked.
Full incident history: CLAUDE_HISTORY.md.

**REMOVED — Order Ticket Bracket/template re-wire (2026-10-16)** — Ticket-tab template binding, removed with the Bracket/Template/GTT system. Generalizable: an effect inside a component kept mounted-but-hidden must gate on its visibility flag before it writes any shared or bound state. Full history: CLAUDE_HISTORY.md.

**Basket leg tagged to a stale account after switching accounts mid-build (2026-11-18, commit `c5dac304`)** —
A hidden `OrderTicket` kept a one-shot `_account` mirror, so new basket legs carried the pre-switch account. A
continuous re-sync effect ([OrderTicket.svelte:1562-1566](../../frontend/src/lib/order/OrderTicket.svelte#L1562)) fixes it, and the account
echo effect ([:1574](../../frontend/src/lib/order/OrderTicket.svelte#L1574)) returns early on `suspended`. `_mergeIntoBasket`
([OptionChainTab.svelte:594](../../frontend/src/lib/order/OptionChainTab.svelte#L594)) and `_netAgainstBasket`
([:618](../../frontend/src/lib/order/OptionChainTab.svelte#L618)) now match on `account` as well as `sym` + `side`.
Invariant: an effect inside a mounted-but-hidden component never writes shared account state, and a basket leg is matched and tagged by the account it was staged under.
Full history: CLAUDE_HISTORY.md.

**REMOVED — Bracket default scope on the Ticket tab (2026-11-01)** — The Bracket default-scope resolution and side-flip clearing went with the Bracket/Template/GTT system. Generalizable: when several UI spots derive the same default, they must resolve one shared scope expression, not each their own. Full history: CLAUDE_HISTORY.md.

**REMOVED — Ticket preview template-resolve degrade (2026-11-02)** — The retired Bracket preview's broad-except degrade
(structured 200 instead of a raw 500). Generalizable: a read-only preview degrades rather than raw-500 on a transient resolver failure.
Still live: `InstrumentsCacheMissError(ValueError)` ([base.py:29](../../backend/brokers/base.py#L29)) is raised only from the `lot_size<=1` branch of `_validate_exchange_qty_multiple` ([base.py:73](../../backend/brokers/base.py#L73)); sub-lot and non-multiple quantities must never be retried.
Full history: CLAUDE_HISTORY.md.

**REMOVED — retry wrapper around the Ticket preview's template resolve (2026-11-02)** — Built, then removed when it was
found unreachable (the preview short-circuits before any broker call). Generalizable: a retry or recovery mechanism must be verified reachable on the real failure path it claims to protect before it ships.
Still live: `InstrumentsCacheMissError` typing ([base.py:29](../../backend/brokers/base.py#L29)).
Full history: CLAUDE_HISTORY.md.

**REMOVED — Chain live-wing confirmation badge (2026-11-02)** — A read-only badge on the Chain strike cell for a live Bracket wing.
Generalizable: keep read-only confirmation state out of any pre-submit staging array, so a later Submit cannot re-place a live order.
Full history: CLAUDE_HISTORY.md.

**REMOVED — Chain Bracket scope carry-forward (2026-11-02)** — A Default re-bound and flashed on a Chain scope change, instead of clearing silently.
Generalizable: a scope change must never silently drop an armed default, and a named user pick is never auto-changed.
Full history: CLAUDE_HISTORY.md.

**REMOVED — Bracket status pill on the order card (2026-11-02)** — The Pending / Tmpl Hold / Active pill and its one-click hold release.
Generalizable: derive a status pill from the row's own fields, and let only a real held state trigger a release.
Full history: CLAUDE_HISTORY.md.

**Chase countdown column minimum-width guard on mobile (2026-10-16, commit de68fbda)** — The age/countdown column in `ChaseCard.svelte` had no minimum width (`minmax(0, 0.6fr)`), allowing it to shrink to unreadable slivers on narrow mobile viewports competing with 8+ other columns and a locked-minimum kill button. Fixed by setting `minmax(2.1rem, 0.6fr)` in both `.cc-row` and `.cc-compact .cc-row` grid templates.

**ChaseCard header-drawer column floors on mobile (2026-10-23; commit `bcb9bad6`)** — Every non-compact `.cc-row`
track in `ChaseCard.svelte` has a content-derived floor ([ChaseCard.svelte:729-744](../../frontend/src/lib/order/ChaseCard.svelte#L729));
when the container is narrower than the floors, the `.cc-grid` scrolls. The compact override ([:754-760](../../frontend/src/lib/order/ChaseCard.svelte#L754))
keeps its `minmax(0, …)` tracks.
Invariant: a grid track may not squeeze its content past legibility. Overflow scrolls instead.
Full history: CLAUDE_HISTORY.md.

**Chase, Draft and Hedge are disabled, never hidden, while the other is on (2026-11-28)** — While Draft is on, Chase
is greyed and inert, not unmounted, so the layout does not shift. Chain: the CHASE cluster takes `.oes-chase-protected`
([OptionChainTab.svelte:2160](../../frontend/src/lib/order/OptionChainTab.svelte#L2160)); DRAFT is `disabled={hedgeOn}`
([:1524-1530](../../frontend/src/lib/order/OptionChainTab.svelte#L1524)); HEDGE is `disabled={draftMode || _hedgeUnsupportedBfo}`
([:1557-1563](../../frontend/src/lib/order/OptionChainTab.svelte#L1557)); turning Draft on clears `hedgeOn` ([:159-161](../../frontend/src/lib/order/OptionChainTab.svelte#L159)).
Ticket: CHASE is gated on order type only (`_chaseEnabled`, [SymbolPanel.svelte:1390](../../frontend/src/lib/SymbolPanel.svelte#L1390));
Draft ON adds `.oes-chase-protected` ([SymbolPanel.svelte:2522](../../frontend/src/lib/SymbolPanel.svelte#L2522), CSS [:4449](../../frontend/src/lib/SymbolPanel.svelte#L4449)).
The CHASE cluster is always rendered ([OptionChainTab.svelte:1481](../../frontend/src/lib/order/OptionChainTab.svelte#L1481)); HEDGE also disables for SENSEX/BANKEX ([OptionChainTab.svelte:251](../../frontend/src/lib/order/OptionChainTab.svelte#L251)); the DRAFT toggle renders at [SymbolPanel.svelte:2578-2586](../../frontend/src/lib/SymbolPanel.svelte#L2578) and the shared submit tooltip at [SymbolPanel.svelte:3092](../../frontend/src/lib/SymbolPanel.svelte#L3092).
Hedge is Chain-only.
Invariant: while Draft is on, Chase is displayed inert and never unmounted. Draft and Hedge are never both on, and neither control is hidden by the other, only disabled.
Full history: CLAUDE_HISTORY.md.

**Order-ticket current quantity — `heldQtyFor` / `_effCurrentQty` (2026-11; commit `d2f3eb5e9`)** —
- `heldQtyFor(sym, account, positionRows)` ([spreadGate.js:308](../../frontend/src/lib/data/spreadGate.js#L308))
  returns the signed held quantity for one symbol and account, summed across product rows. It is the
  same cross-product sum `isCloseIntentLeg` uses. It is correct for open/close classification, not for
  execution-time product resolution.
- `OrderTicket.svelte` derives `_liveHeldQty` from `portfolioStore.positions.rows` ([:1933-1938](../../frontend/src/lib/order/OrderTicket.svelte#L1933)).
  `_effCurrentQty` ([:1952-1955](../../frontend/src/lib/order/OrderTicket.svelte#L1952)) is the single source every
  open/close and margin-chip read in the file uses. It trusts the host's `currentQty` prop only when that is
  non-zero and the ticket has not resolved to a different contract from the host's `symbol`. Otherwise it
  uses the live lookup.
- **Known gap, open.** `_liveHeldQty` returns 0 for equity ([:1934](../../frontend/src/lib/order/OrderTicket.svelte#L1934)),
  because a same-day holdings sale appears as a negative CNC position row. So the equity `cash_released` branch
  of `marginChipMode` ([orderTicketSubmit.js:89-101](../../frontend/src/lib/order/orderTicketSubmit.js#L89)) fires only
  when the host passes `currentQty` explicitly. Per the 2026-11-28 audit, a ticket opened from the watchlist never
  gets it for equity. Needs an operator decision on whether equity held quantity should also resolve from the
  position row.

**`resolveChipCashFlowKind` — the one margin-chip classifier (2026-11; commit `381b5dcf0`)** —
`resolveChipCashFlowKind(meta, { currentQty, orderQty })` ([orderTicketSubmit.js:145-159](../../frontend/src/lib/order/orderTicketSubmit.js#L145))
is the canonical resolver for the margin chip's `cashFlowKind`. It returns the meta's own value when set.
Otherwise it delegates to `marginChipMode()` ([:152](../../frontend/src/lib/order/orderTicketSubmit.js#L152)), replacing an
earlier duplicate classification that could diverge from it. `SymbolPanel.svelte` calls it at
[:1188](../../frontend/src/lib/SymbolPanel.svelte#L1188) and [:1210](../../frontend/src/lib/SymbolPanel.svelte#L1210). Do not add a
second classifier.

**`resolveHedgeParentChange` — the hedge leg follows its parent's lots 1:1 (2026-11-28)** —
`resolveHedgeParentChange(sig, parent)` ([spreadGate.js:263-282](../../frontend/src/lib/data/spreadGate.js#L263)) returns
keep, resize or remove. A parent lots change returns `resize`, which sets the hedge's lots to the parent's new lots.
A symbol, side or account change removes the hedge. `OptionChainTab` applies it in an effect
([:977-1013](../../frontend/src/lib/order/OptionChainTab.svelte#L977), decision at [:985](../../frontend/src/lib/order/OptionChainTab.svelte#L985)).
- **Known behaviour, flagged.** A manual stepper edit to the hedge leg's own lots is overwritten the next time the
  parent's lots change. This is documented but not yet approved by the operator as the intended tradeoff.


**Order Ticket Chase/Draft click-to-pin tooltips (2026-10-16, commit bd2f0946)** — "(i)" InfoHint chips beside the CHASE and DRAFT labels in `SymbolPanel.svelte` and `OrderTicket.svelte`, kept separate from their toggles so help clicks never flip order behaviour. The CHASE tooltip shows per-tier wait times from `backend/api/routes/orders_helpers.py:_live_chase_config`. Test: `frontend/e2e/order_ticket_chase_bracket_draft_tooltips.spec.js`.
- The BRACKET tooltip went with the **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11)**; history only.

**Order pill never showed or updated its limit price (2026-11-18, commit `db3756af`)** — A resting order's `average_price: 0` read as a fill, so the pill showed "0.00" instead of the live limit. Only a value `> 0` counts as a fill in `OrderCard.svelte` `_filled` ([:123](../../frontend/src/lib/order/OrderCard.svelte#L123)) and `_slippage()` ([:139](../../frontend/src/lib/order/OrderCard.svelte#L139)).
Invariant: a zero or missing average price is never a fill price. An OPEN order displays its live limit.
Full history: CLAUDE_HISTORY.md.

**Order price tick-rounding (2026-09-28, commit 4c61e47f)** — Tick-snapped prices carried IEEE 754 residue and Kite rejected them. `OrderTicket.svelte:_roundToTick` and `backend/api/routes/orders_helpers.py:_align_price_to_tick` now re-round the result to the tick's own precision: `Number(result.toFixed(decimalPlaces))`.
Invariant: tick-snap results are always rounded to the tick's own precision before transmission to broker.
Full history: CLAUDE_HISTORY.md.

**Order-lifecycle races — final-status guards and locking (2026-09-28, commit 97ed1c8c)** — Status writers refuse to
overwrite `ALGO_ORDER_FINAL_STATUSES` (`{FILLED, REJECTED}`, [backend/api/models.py](../../backend/api/models.py)); CANCELLED, CANCEL_FAILED and UNFILLED stay writable because a resting broker order may still fill. Mutation paths lock the row with `.with_for_update()` (`orders_postback.py:_pb_event_kite`, `orders_postback.py:_sync_algo_order_rows`, `chase.py:_chase_terminal_update_db`, `orders.py:list_active_chases`). Every path into FILLED calls `_pb_write_ledger_fills`. Take-profit arming checks for its child under the lock and threads `filled_qty` and `parent_product` explicitly; chase applies the Kite postback's offsetting-position guard.
Invariant: admin reconcile (`orders.py:list_active_chases`) is exempt from the final-status guard, because it is the repair path that corrects stuck rows from broker truth.
Full history: CLAUDE_HISTORY.md.

**Cancel paths must call chase's `mark_killed()` (2026-10-15, commit ecc829c8)** — Chase re-places any order it does not see marked killed. Every operator cancel path (admin `cancel_order` route, agent `_action_live_cancel_order`, `_al_cancel_broker_orders`) calls `mark_killed(order_id)` BEFORE the broker cancel. The Kill route marks the algo-order id first, via `mark_order_killed()` ([chase.py:687](../../backend/api/algo/chase.py#L687)), so the marker survives a broker-id swap (`kill_chase`, [orders.py:1988](../../backend/api/routes/orders.py#L1988)). `POST /api/orders/cancel-all` reuses `cancel_all_orders_scoped()`.
Invariant: any operator-initiated cancel — UI, agent DO-action, or CLI — must call `mark_killed()` so chase never re-places a genuinely cancelled order. A cancel that stops a running chase also persists the kill intent (`persist_kill_intent`), so a restart does not resume it (#192).
Full history: CLAUDE_HISTORY.md.

**Chase live attempts, broker cancel throttling, superseded-row dedup, header chase popup (2026-10-23)** — `AlgoOrder.attempts` is written on every cancel-and-replace sync ([chase.py:1137](../../backend/api/algo/chase.py#L1137), [:1166-1167](../../backend/api/algo/chase.py#L1166)). Kite and Groww `cancel_order` are rate-limited ([kite.py:504](../../backend/brokers/adapters/kite.py#L504), [groww.py:1411](../../backend/brokers/adapters/groww.py#L1411)). `OrderBook.svelte` suppresses a superseded broker id for 25 s ([OrderBook.svelte:92-104](../../frontend/src/lib/OrderBook.svelte#L92), [:255-267](../../frontend/src/lib/OrderBook.svelte#L255)). The header chase popup mounts a non-compact `<ChaseCard>` ([+layout.svelte:1611](<../../frontend/src/routes/(algo)/+layout.svelte#L1611>)).
Invariant: a chase's `attempts` reflects the in-flight cancel-and-replace, and a superseded broker order must never render as an independent open order while its own cancel is pending. Any operator cancel path must also call `mark_killed()` (see the entry above).
Full history: CLAUDE_HISTORY.md.

**Chase robustness round 2 — fail-closed finalization, stuck/timeout detection, header drawer, ChaseCard remount-loop fix (2026-10-23)** —
An unknown-fate abort writes `CANCEL_FAILED`, never `REJECTED` ([ALGO_ORDER_FINAL_STATUSES](../../backend/api/models.py), see Order-lifecycle races). `_run()` ([chase.py](../../backend/api/algo/chase.py)) caps each broker call at 30 s; a `_place_order` timeout takes a non-retrying ambiguous-abort path, and a wall-clock stuck detector aborts and alerts. `get_broker_order_truth()` / `apply_order_truth()` ([orders_helpers.py:730](../../backend/api/routes/orders_helpers.py#L730), [:762](../../backend/api/routes/orders_helpers.py#L762)) are the one broker-truth accessor. `superseded_broker_order_ids_json` is written before the replacement is placed ([chase.py:886](../../backend/api/algo/chase.py#L886)). The countdown gates on `OPEN` only. ntfy is a binary action-required gate decided at dispatch. The header chase drawer opens the non-compact ChaseCard, and `/orders` runs one always-mounted instance, with a `_loadedOnce` guard against the remount loop.
Invariant: a chase never finalizes an order whose broker fate it cannot confirm. A bound value written by several component instances must be written only once its writer holds real data.
Full history: CLAUDE_HISTORY.md.

**Chase Kill lifecycle — algo-order-keyed kill, re-killable CANCEL_FAILED, truthful `ok` (2026-10-23)** — `kill_chase` ([orders.py:1988](../../backend/api/routes/orders.py#L1988)) marks the algo order first, retries a dispatch race via `_rco_kill_resolve_dispatch_race` ([orders.py:1577](../../backend/api/routes/orders.py#L1577)), and returns `pending: true` while still ambiguous. `ok` is the real outcome (`test_kill_chase_paper.py`). A `CANCEL_FAILED` row is re-killable after a broker-truth check. `ChaseCard.svelte` `_kill()` treats success as `!!r?.ok && !r?.err`.
Invariant: a Kill response never reports success for an unconfirmed cancel. A Kill never writes a terminal status while a chase still owns the row.
Deploy coupling: `fa70a893` requires `6ba6936e`; `d53ad4c9` pairs with `fa70a893`. Ship together.
Full history: CLAUDE_HISTORY.md.

**REMOVED — Retry-attach per-row lock across placement and persist (2026-11-01)** — The retry path's attach was a
Bracket/Template/GTT operation, removed with that system. Generalizable: when two triggers can act on the same row, hold one lock across both the placement and the persist of the record that makes the action idempotent, so no concurrent trigger can act in between. Full history: CLAUDE_HISTORY.md.

**Order reconcile consolidated onto one accessor; periodic order-poll sweep; postback follow-up (2026-10-23)** —
`list_active_chases`, the admin reconcile routes (`backend/api/routes/orders.py`) and the open-order watchdog all use `get_broker_order_truth()` / `apply_order_truth()`. `reconcile_row_and_followup()` ([order_poll.py:66](../../backend/api/algo/order_poll.py#L66)) adds the side effects on a genuine FILLED correction (ws-resubscribe via `_subscribe_filled_pairs`, an urgent `order_correction` alert) — its own docstring still claims a "template attach" side effect too, but that call was removed with the Bracket/Template/GTT system (T3.1, 2026-11) and never replaced; the docstring is stale, the code is not. It is a no-op while `is_chase_active()` ([chase.py:722](../../backend/api/algo/chase.py#L722)); only chase's own check passes `owning_chase=True` ([`_ch_periodic_broker_truth_check`, chase.py:3046](../../backend/api/algo/chase.py#L3046)), and the backstop `_ch_backstop_reconcile_one` ([chase.py:824](../../backend/api/algo/chase.py#L824)) runs after the marker clears. `_task_order_poll()` ([order_poll.py:258](../../backend/api/algo/order_poll.py#L258)) sweeps every live OPEN / CANCEL_FAILED order every 5 min. `_pb_followup_verify` runs 5 s after each terminal postback ([orders_postback.py:940](../../backend/api/routes/orders_postback.py#L940)). Admin bulk `missing` now means "broker response unavailable", and per-card reconcile returns `truth.available=False` instead of HTTP 502. `recover_live_chases()` re-verifies each order with a targeted lookup before resuming it.
Invariant: a reconcile never resolves an order to `UNFILLED` on a missing or empty broker response.
Full history: CLAUDE_HISTORY.md.

**Chase correctness — restart safety and circuit-breaker scope (2026-10-23)** — `_recover_query_and_cancel_resting` ([background.py:8012](../../backend/api/background.py#L8012)) refuses to restart a chase when its cancel cannot be confirmed gone, and `recover_live_chases()` ([background.py:8193](../../backend/api/background.py#L8193)) skips that restart. A `ChaseConfirmTimeout` ([orders_helpers.py:294](../../backend/api/routes/orders_helpers.py#L294)) is not a broker rejection and does not count toward the circuit breaker.
Invariant: restart and abort paths never guess broker fate. The circuit breaker counts only real rejections.
Full history: CLAUDE_HISTORY.md.

**Live ticket placement fail-closed on AlgoOrder pre-persist (2026-09-28, commit 8fca413b)** — A failed pre-persist of the `AlgoOrder` row now refuses the order with HTTP 503 (`orders_place.py:ticket_order_handler`) instead of placing it untracked.
Full history: CLAUDE_HISTORY.md.

**OrderBook no longer flickers on transient broker-fetch failure (2026-09-28, commit 298cd38c)** — `OrderBook.svelte` freezes to last-known-good broker state on a failed fetch, never collapsing to stale algo-only rows.
Full history: CLAUDE_HISTORY.md.

**Multi-leg basket submit must not close the SymbolPanel modal mid-placement (2026-10-16)** — `SymbolPanel.svelte:submitBasket()` calls the host's `onSubmit` once per placed leg, so hosts must not close on the first call; `MarketPulse.svelte` shows a toast instead.
Invariant: a `SymbolPanel` host's `onSubmit` must never assume "called once" — basket submits call it N times, and closing on the first call truncates the UI mid-placement even when every leg succeeds.
Full history: CLAUDE_HISTORY.md.

**Qty +/- stepper on a staged basket pill removes the leg at zero (2026-11-18, commit `46353a1d`)** — The generic pill
stepper ([SymbolPanel.svelte:2644-2645](../../frontend/src/lib/SymbolPanel.svelte#L2644)) calls `removeBasketLeg(i)` ([:2708](../../frontend/src/lib/SymbolPanel.svelte#L2708)) at zero rather than clamping at 1.
Invariant: a route that reduces a staged leg to zero removes it. No staged leg sits at qty 0 with its minus disabled.
Full history: CLAUDE_HISTORY.md.

**Order-ticket "Market closed" false warning on MCX CE/PE cache miss (2026-10-23, commit `20b3b71a`)** — The root-future rescue in `exchangeOptions` and `_resolvedExchange` ([OrderTicket.svelte](../../frontend/src/lib/order/OrderTicket.svelte)) now covers CE/PE as well as FUT, so a cache miss no longer resolves to a false "Market closed" warning. The backend segment gate was never affected.
Full history: CLAUDE_HISTORY.md.

**Order submission gated on market depth; chase classifies recoverable vs non-recoverable failures (2026-10)** — Submit stays
disabled until the active strike's own depth has loaded: `OrderTicket.svelte` resets `_lastQuote` on each strike change and derives `_depthPending`, which SymbolPanel's shared Submit mirrors. In chase, `_ch_is_recoverable_error()` ([chase.py](../../backend/api/algo/chase.py)) aborts only on `BrokerInputError` / `BrokerCapabilityError` / `BrokerAuthError`; other failures retry (cap `_MAX_CHASE_ERRORS = 3`), and rate-limit errors back off `_CH_RATE_LIMIT_BACKOFF_SECONDS = 30`. A broker REJECTED poll is re-checked by `_ch_rejection_is_recoverable()`; a price-shaped reason returns `"rejected_continue"`, handled like `"cancelled_continue"`.
Invariant: margin, insufficient-funds, RMS, risk and permission rejections are never recoverable, even when the message also mentions price; `_CH_NON_RECOVERABLE_REJECTION_HINTS` is checked first.
Full history: CLAUDE_HISTORY.md.


**Fan-out actions (`cancel_all_orders`, `chase_close_positions`) scope by role/user as well as account (2026-10-31)** —
`scope` gained `role`/`user`, restricted to `role='trader'` (the only role with a per-user `assigned_accounts` list; `_FIRM_WIDE_ROLES` in `rbac.py`).
A non-trader role or user raises `ValueError`. An empty resolution narrows to zero accounts (the trader fail-safe). Single-target actions are out of scope.
- Resolvers `_al_resolve_scope_accounts()`, `_al_accounts_for_trader_role()`, `_al_accounts_for_trader_user()` ([actions_live.py](../../backend/api/algo/actions_live.py)).
  `_al_positions_filter()` treats an explicit empty iterable as "no accounts", never "keep everything". Exposed on `POST /api/orders/cancel-all`.
- **Open, deliberate:** not extended to the paper/sim mirrors `_live_positions_in_scope` / `_sim_positions_in_scope` (live-only).
- Tests: `test_action_scope_role_user_2026_10_31.py`.
- Invariant: omitting role/user entirely is a complete no-op — every already-saved agent using
  `scope='total'`/`'account'` behaves identically to before this change.

Full incident history: CLAUDE_HISTORY.md.


**`diagnose_live_failure`'s margin re-check describes what it observed, never a root cause (2026-10-31)** — The post-failure
`basket_order_margins` re-check runs after a race window, so it cannot tell a transient shortfall that has since recovered from a permission issue.
The message states the observation and appends Kite's original `kite_error` text ([actions_preflight.py](../../backend/api/algo/actions_preflight.py) `diagnose_live_failure()`).
Test: `test_diagnose_live_failure_message.py`. Invariant: a diagnostic that runs after a race-prone window
must describe what it observed, never assert a specific root cause it cannot actually distinguish from
the alternative.


**F&O order qty convention** — API now accepts LOTS as input for instruments with 
`lot_size > 1`. `backend/api/routes/orders_place.py:_ticket_validate_input` converts 
lots → contracts (`contracts = lots × lot_size`) at the request boundary. G2 (5-lot cap, 
MCX 20-lot cap) checks against lots directly. Frontend sends `_lots` for F&O; raw qty 
for equity. Applies to `/api/orders/ticket`, `/api/orders/basket`, and preview routes.

**Option qty vs lot_size** — Kite ships MCX intraday fields in lots, NSE in contracts. 
Double-check every multiplication. Has caused multi-lakh P&L distortion + 20× over-orders.

**REMOVED — GTT template-layer translate_qty (2026-07 → 2026-11).** The Bracket/Template/GTT attach path converted qty per leg before `place_gtt`. Generic lesson: a broker `place_*` call does not auto-translate contracts to lots, so every qty-bearing call must go through `broker.translate_qty` first — full history: CLAUDE_HISTORY.md.

**G1 guards on close paths** — Ticket handler: G1 (LOT_MULTIPLE) removed from `_ticket_enforce_lot_and_fat_finger` after the lots-convention refactor, since `lots × lot_size` is a valid multiple by construction. Remaining G1 defense: the `_arm_take_profit` live path has an inline G1 guard before `broker.place_order` (no `run_preflight` — G2 skipped). G2 (FAT_FINGER_5_LOT_CAP) is bypassed via `intent="close"`. A blocked close writes a REJECTED AlgoOrder + alert; the chase loop uses `continue` so other positions proceed. The 50-lot adapter ceiling in `kite.py:place_order` is bypassed when `intent="close"`; it only guards new open orders. The GTT-layer G1 clause was removed with the Bracket/Template/GTT system — full history: CLAUDE_HISTORY.md.

**REMOVED — G1 pre-check in the GTT template layer (2026-11).** Removed with the Bracket/Template/GTT system — full history: CLAUDE_HISTORY.md.

**Verified-intent propagation — a claimed `intent="close"` is verified once and propagated (2026-09-27).** `_verify_close_intent` ([orders_place.py](../../backend/api/routes/orders_place.py)) checks sign and magnitude against the real broker position. Its result is written back to `data.intent` in `_ticket_enforce_lot_and_fat_finger`, so every downstream guard reads the verified value. `/basket` had the same bypass, fixed per F&O leg via `_leg_verified_intent` in [orders_basket.py](../../backend/api/routes/orders_basket.py). A cold-cache lot-size failure is now a per-leg `BasketLegResult(status="error")` rather than an aborted batch, and any non-ok preflight result rejects only its own leg. The lot-cap literals are single-sourced as `MCX_MAX_LOTS` / `FO_FAT_FINGER_LOT_CAP` in [actions_preflight.py](../../backend/api/algo/actions_preflight.py) (`_preflight_validate_lots`). Chain orders go through `/ticket` and are covered. Full history: CLAUDE_HISTORY.md.
Invariant: a claimed `intent="close"` must be verified ONCE and propagated, never re-read raw downstream.

**Cross-reference — margin-gate close exemption (2026-10-20):** `_preflight_emit_margin_blocker` ([actions_preflight.py:518](../../backend/api/algo/actions_preflight.py#L518)) re-runs `_verify_close_intent` inside the shared gate. Step 0 of `run_preflight` (the G2 bypass) still reads the raw `order["intent"]`, which is safe because live callers pass verified or position-derived values. See the Dhan/Groww entry below.

**Dhan/Groww margin-shortfall gate was structurally inert; close exemption and log-only default (2026-10-20).** `_preflight_leg_required` ([actions_preflight.py:272](../../backend/api/algo/actions_preflight.py#L272)) read only Kite's nested shape, so Dhan/Groww's flat margin dict always gave `required=0` and the gate never fired. Fixed: a flat top-level `total` is parsed; a missing field is `None`, never `0.0` (`_dhan_num_or_none`, `_gf_or_none`); a basket with any `None` leg is `None` overall. Groww's SDK takes a batch signature `(segment, orders)`, so `basket_order_margins` ([groww.py:1131](../../backend/brokers/adapters/groww.py#L1131)) makes one call per order. Dhan's flat shape: [dhan.py:1297](../../backend/brokers/adapters/dhan.py#L1297).
- **Close exemption.** `_preflight_emit_margin_blocker` ([actions_preflight.py:518](../../backend/api/algo/actions_preflight.py#L518)) is the only place a MARGIN_SHORTFALL or INSUFFICIENT_FUNDS blocker is appended. For Dhan/Groww only, it re-runs `_verify_close_intent` ([orders_place.py:484](../../backend/api/routes/orders_place.py#L484)); a verified close skips the block, and a verification error fails closed. Kite is excluded (`basket_order_margins` nets closes itself).
- **Settings.** `_preflight_margin_policy` ([actions_preflight.py:476](../../backend/api/algo/actions_preflight.py#L476)) reads `preflight.enforce_margin_dhan` and `preflight.enforce_margin_groww` ([settings.py:696](../../backend/shared/helpers/settings.py#L696), [:703](../../backend/shared/helpers/settings.py#L703)). Both **default `False`** (log-only: `diag["margin_would_block"]` and a `[PREFLIGHT] margin gate LOG-ONLY` WARNING). Flip on `/admin/settings`, no deploy. Kite was always enforced before 2026-12-16. Since then no broker's margin estimate blocks placement unless `preflight.margin_blocks_placement` is true (see the 2026-12-16 entry at the end of this file).
- **Close-path defaults.** `_parse_broker_call_fields` ([actions_preflight.py:999](../../backend/api/algo/actions_preflight.py#L999)) defaults a missing side to BUY and product to NRML. `_action_live_close_position` and `_chase_build_tasks` ([actions_live.py](../../backend/api/algo/actions_live.py)) now pass the real side and product (`_fetch_net_position_product`, [orders_place.py:434](../../backend/api/routes/orders_place.py#L434)); NaN products are guarded too.
- **Naked margin preview matches enforcement (still live).** The ticket margin preview sends no `paired_legs`, matching submit-time enforcement exactly — see `OrderTicket.svelte:2008`, `:2099` and `SymbolPanel.svelte:1253`. `/preflight` still accepts `paired_legs` ([orders.py:1403-1408](../../backend/api/routes/orders.py#L1403)) for read-only API callers, but only as an informational netted verdict, never a placement gate.
- **Generic lessons from removed Bracket/Template/GTT sub-bullets.** A `RemoteBroker` override that forwards to conn_service must not fail closed on a transport or whitelist failure while conn_service's upgrade is deploy-coupled to a later prod push; the safe default is the pre-existing no-op ([remote_broker.py:256](../../backend/brokers/client/remote_broker.py#L256)). A display must never disagree with enforcement, and enforcement is never loosened to match a display.
- Test: `test_dhan_groww_margin_shape.py::test_basket_order_margins_calls_real_batch_signature` (uses `create_autospec(GrowwAPI)`, because a bare mock accepts any kwargs, which is how the signature bug went unnoticed).
- Status: Dhan's parser fix is live-confirmed; Groww's margin numbers are not yet live-confirmed (they need a prod deploy for conn_service). Full history: CLAUDE_HISTORY.md.
- Invariant: an absent margin field is `None`, never `0`. A margin gate that reads `0` for missing data is not a gate. Dhan/Groww stay log-only until the operator flips the setting after confirming real numbers via the `[MARGIN-RAW-DHAN]` / `[MARGIN-RAW-GROWW]` lines (see Things to Avoid for why those land late on dev).

**Lot/contract oversize guards (2026-09-24, commit f5db7765)** — Seven lot-vs-contract normalization bugs (C1–C7) across chase, scale-out, stop ratchet and modify paths were fixed. Rules:
- **Chase cumulative fills.** `chase_order()` keeps one `cumulative_filled` counter across cancel-and-replace attempts; `_ch_capture_late_fill()` folds any fill that raced the cancel before the replacement is sized.
- **`_exchange_contracts_to_wire` raises** `ValueError` on sub-lot or non-multiple MCX/NCO qty rather than flooring. Callers must pass a clean lot multiple. The shared checks live in `_validate_exchange_qty_multiple` ([base.py](../../backend/brokers/base.py)); `GrowwBroker.translate_qty` ([groww.py](../../backend/brokers/adapters/groww.py)) calls it explicitly, because Groww sends contracts on the wire.
- **G1 lot-multiple applies uniformly.** The MCX/NCO skip is gone from `actions_preflight.py`; positions are converted to contracts first (`broker_apis.py:_annotate_lot_size`).
- **Restart recovery converts both sides.** `_recover_chase_already_filled()` reverse-translates `quantity` and `filled_quantity` via `_ch_reverse_translate_mcx_filled()` (gated by `_MCX_LOTS_CONVENTION_BROKERS`).
- **Never replace an order without verifying the cancel.** `_ch_capture_late_fill` returns `cancel_confirmed` (fail-safe False). `_ch_cancel_and_capture` aborts the chase (CRITICAL + urgent ntfy) when `remaining_qty > 0` and the cancel is unconfirmed. `_ch_exhaust_max_attempts` ([chase.py:2265](../../backend/api/algo/chase.py#L2265)) and `_ch_abort_stuck` ([chase.py:3156](../../backend/api/algo/chase.py#L3156)) record FILLED when a final read shows `cumulative_filled == quantity`. The abort writes `CANCEL_FAILED`, never `REJECTED`.
- **Modify uses the same conversion.** `order_replace.py` takes the contract from the AlgoOrder row (else the broker order), then runs the G1 check and `broker.translate_qty()` (`actions_live.py:_al_modify_resolve_qty`), failing closed on resolution failure.
- Invariant (derived from the entry's rules): a broker payload carries a clean lot multiple in the broker's wire unit, and any adapter that does not convert must still validate. Full history, including the removed `modify_gtt` ceiling: CLAUDE_HISTORY.md.

**REMOVED — Template attach paper/sim mode gate (2026-09-30).** A templated fill in paper, sim or replay mode must never reach the broker-placing attach path. Generic lesson: a safety-critical `mode` kwarg stays required with no default, so a forgotten argument fails with TypeError rather than silently taking the live branch — full history: CLAUDE_HISTORY.md.

**REMOVED — Template and bracket attach hardening (2026-10-23).** Nine fixes to the attach path covered in-lock retry re-checks, persist-failure holds, scale-out OCO pairing, the override-only close gate, and validation. Generic lesson: a side effect that cannot be recorded after an external placement must hold and alert, never be silently retried into a duplicate — full history: CLAUDE_HISTORY.md.

**REMOVED — Template 5 TP order type (2026-11-02).** A template's exit order type was corrected in its mirrored table only after the live path proved to read the other copy. Generic lesson: when a config value is mirrored in two tables and the live path reads only one, an edit to the other copy silently has no effect, so check both — full history: CLAUDE_HISTORY.md.

**Operator-facing hold text reads "Held", across every hold category (#226).** Chip, card badge, ghost and list labels, and the `Held: ...` detail and event text, never say "Pending". The DB kind stays `held`. Rows held before #226 keep a `Pending: ...` detail in the database; nothing parses that prefix. Older history: CLAUDE_HISTORY.md.

**REMOVED — Template-exit hold toast (2026-11-02).** A held exit showed a "Pending" toast instead of a failed-attach toast. Generic lesson: a held-pending-release state must never be reported as a failed attempt — full history: CLAUDE_HISTORY.md.

**REMOVED — Basket per-order template-exit hold override (2026-11-02).** Basket legs carried a per-order hold value that the ticket route already threaded — full history: CLAUDE_HISTORY.md.

**Held Orders card lists every hold category, not just template-exit (2026-11-02; test: `test_held_orders_template_exit_visibility.py`).** The list query — `or_(status=="HELD", hold_json.isnot(None))`, [`orders_held.py:21-23`](../../backend/api/routes/orders_held.py#L21) — already includes a hold whose parent stays FILLED (not only `status='HELD'`). Before investigating a "held order missing from the card" report, check this `or_` clause first; the template-exit trigger this was originally built for is gone, the query and its coverage of EXPIRY_CLOSE/AGENT_CLOSE holds is not. Full history: CLAUDE_HISTORY.md.

**REMOVED — Chain template scope and remembered preference (2026-09-30).** Scope resolution on Chain moved to the focused leg, and an explicit in-session choice overrides a remembered UI preference. Generic lesson: a remembered preference must never override an explicit choice made in the current session — full history: CLAUDE_HISTORY.md.

**Fill bookkeeping completeness — filled_quantity and the FILLED status vocabulary (2026-09-30, commit b8bd1b7b).** Postback and reconcile writers set `filled_quantity` on every transition to FILLED, copied from the row's own contracts `quantity` (never the broker's lot-denominated filled qty). Writers: `_rco_apply_fill_price` ([orders.py:198](../../backend/api/routes/orders.py#L198)), `_rco_stamp_fill_price` (orders.py:1124), `_rco_reconcile_apply_target` (orders.py:1251), `_pb_apply_status_to_row` ([orders_postback.py:475](../../backend/api/routes/orders_postback.py#L475)), `_sync_apply_row_status` (orders_postback.py:134), and chase.py's Dhan/Groww writer. OrderBook and LogPanel treat `COMPLETE` and `FILLED` as filled. Full history: CLAUDE_HISTORY.md.
Invariant: filled_quantity must be written whenever a row transitions to FILLED, copied from the row's own contracts quantity, and status-display predicates must recognize both broker (COMPLETE) and algo (FILLED) vocabulary. (The original wing-order/`attached_gtts_json` clause of this invariant is moot — that column and the Retry-attach route it fed were removed with Bracket/Template/GTT, T3.1, 2026-11.)

**Post-fill position freshness (2026-09-30, commit b8bd1b7b).** The post-fill refresh busts both the raw broker cache and the 30s route cache (`invalidate("positions")`, `invalidate("holdings")`, [orders.py:633-634](../../backend/api/routes/orders.py#L633)), and threads an explicit `force_refresh` through to conn_service's `/internal/positions?force=1`. A routine TTL-expiry auto-force must not also force the conn-service hop; only an explicit `force_refresh=True` does.
Invariant: post-fill position refresh must invalidate both raw broker-cache and route-level cache, and must thread an explicit force-refresh flag through the conn-service to bust its own TTL; TTL-expiry auto-forces must not compound with conn-service forces.

**Lot-size guards: a close is never hard-blocked by an unresolved lot size; opens are; the client lot hint is gone; basket guards tested (2026-12-15)** — From the 1-week audit; completes the lot/contract guards above.
- **`LOT_SIZE_UNKNOWN` on a close is a warning.** In `_preflight_validate_lots()` ([actions_preflight.py:187](../../backend/api/algo/actions_preflight.py#L187)), when the lot size does not resolve (cold instruments cache or unlisted) and the order is a close, it logs `[PREFLIGHT] LOT_SIZE_UNKNOWN ... warning only, not blocking` and appends no blocker (a close reduces risk; the position itself is verified by `_verify_close_intent`). For a non-close order it appends the `LOT_SIZE_UNKNOWN` blocker and `hard_stop` is True ([:193](../../backend/api/algo/actions_preflight.py#L193), [:236-240](../../backend/api/algo/actions_preflight.py#L236)).
- **Lot-1 allowlist derived, not retyped.** `_LOT1_COMMODITY_ROOTS` ([actions_preflight.py:115](../../backend/api/algo/actions_preflight.py#L115)) is built from every `_MCX_LOT_OVERRIDES` entry equal to 1 ([instruments.py:77-114](../../backend/api/routes/instruments.py#L77)), so GOLDPETAL, SILVERMIC, ALUMINI, ZINCMINI, GOLDTEN, SILVER100 and MCXBULLDEX (commodity exchanges only) never raise `LOT_SIZE_UNKNOWN` for an unresolved lot of 1.
- **`lot_size_hint` removed from the sizing path.** `_resolve_fno_qty()` ([orders_place.py:1187](../../backend/api/routes/orders_place.py#L1187)) ignores the client `lot_size_hint`; an unresolved F&O lot size is HTTP 503 ("instruments cache cold"), an `unlisted` (exchange, symbol) is 400, and a client `expect_lot_size` that disagrees with the resolved size is 400. `lot_size_hint` still exists as a schema field ([schemas.py:868](../../backend/api/schemas.py#L868)) and a stale docstring mention at `schemas.py:792`; neither is read for sizing.
- **Basket legs.** [orders_basket.py:587-607](../../backend/api/routes/orders_basket.py#L587) rejects a leg as `unlisted` or on an `expect_lot_size` mismatch with a per-leg `BasketLegResult(status="error")`; other legs proceed. `_bk_log_request` ([:417](../../backend/api/routes/orders_basket.py#L417)) logs the request (account masking not re-verified here).
- **Cold-cache caveat.** `instrument_listing_status` reports `unlisted` only when the index for that exchange is loaded, so a cold cache never rejects a valid instrument; F&O opens are instead refused by the 503 / `LOT_SIZE_UNKNOWN` until the cache warms (about 2 minutes after a restart).
- Invariant: a close is never hard-blocked by an unresolved lot size; an open is never sized from a client-supplied lot hint.
  Tests: `backend/tests/test_lot_unknown_close_and_basket_guards_2026_12_15.py`, `backend/tests/test_order_path_audit_2026_12_15.py`.


**Order-ticket backend fixes — quote failure signalling, single-quote subscription, margin classification (2026-12-16)** —
- **`GET /api/quote/`.** `QuoteResponse` gained `error: str|None` and `stale: bool` (defaults `None`/`False`, backward compatible). `_fetch_ltp` sets `error` to `depth_unavailable` (LTP ok, depth failed), `quote_unavailable` (both failed) or `no_quote` (ltp<=0); `stale` is `error is not None`. HTTP stays 200: the only consumer is `OrderDepth.svelte` (plus an e2e spec), and the frontend keeps its last good quote on `stale`. `_fetch_ltp_cached` adds a 2 s `get_or_fetch` coalescing cache keyed `quote_single:EXCH:SYM`; a failure is raised through the cache (`_QuoteFetchFailed`) so it is never stored.
- **Ticker subscription.** `_subscribe_single_to_ticker` subscribes the requested contract once per process via `subscribe_with_sym` (never bare `subscribe`), resolving the token through `_exchange_walk_order`, so a requested `NCO:` key binds the MCX twin's token. A failure is not remembered, so the next poll retries.
- **Preflight.** In `_preflight_check_margin`, an untyped exception whose text mentions margin/fund/balance is `margin_check_inconclusive` (no blocker); only a typed `BrokerInputError` with those keywords confirms `MARGIN_SHORTFALL`. `diagnostics.margin_wallet` is now set on every margin outcome. Test `test_preflight_basket_margin_raises_margin_keyword` was changed on purpose to use the typed error; the untyped case has its own test.
- **Live AMO outside hours.** `_ticket_gate_market_hours_and_align_price` ignores `variety`; a live ticket on a closed exchange returns 409 "Exchange X is closed..." even for `amo`. Nothing is queued.
- Invariant: a failed broker read never reaches the ticket as a 200 that looks like data, and a margin blocker is never confirmed from error text alone.
  Tests: `backend/tests/test_order_ticket_backend_fixes_2026_12_16.py`.

**Margin estimate never blocks placement by default (2026-12-16)** — `_preflight_emit_margin_blocker` ([actions_preflight.py:686](../../backend/api/algo/actions_preflight.py#L686)) records a would-be MARGIN_SHORTFALL as `diagnostics.margin_advisory` unless `preflight.margin_blocks_placement` is true (default false). The ticket shows it as an info notice ([modalNotice.js](../../frontend/src/lib/order/modalNotice.js)).
- Invariant: a margin estimate never stops an order; the broker's `place_order` verdict is the only authority. The other preflight blockers (SEGMENT_INACTIVE, QTY_FREEZE, ACCOUNT_UNKNOWN) still block. Tests: `test_preflight_margin_never_blocks_2026_12_16.py`, `test_preflight_margin_wallet_advisory_2026_12_16.py`.

**Fire-and-forget chase and order tasks are retained (2026-12)** — `spawn_retained()` ([tasks.py:16](../../backend/shared/helpers/tasks.py#L16)) holds a strong reference to each task until it finishes. Callers: chase take-profit arming and terminal emit ([chase.py](../../backend/api/algo/chase.py)), hold release and resume ([order_release.py](../../backend/api/algo/order_release.py)), and an event write ([actions.py](../../backend/api/algo/actions.py)).
- Invariant: an order-path task is never spawned without a retained reference. The event loop holds only a weak reference, so an unreferenced task can be garbage-collected mid-flight and silently skip a chase terminal event or a TP arm. Test: `backend/tests/test_spawn_retained.py`.

**Internal 5xx errors never leak exception text (2026-12)** — `internal_http_error()` ([http_errors.py:19](../../backend/api/helpers/http_errors.py#L19)) logs the full exception server-side and returns `HTTPException` with the generic detail `"Internal server error"`.
- Invariant: a 5xx response never carries raw exception text (SQL, broker payload, path or account code). 4xx messages built from exceptions are not yet covered (open in the implementation backlog). Test: `backend/tests/test_http_errors_helper.py`.

**Draft mode creates a draft position, never an order (2026-12-23, issue #24)** — a draft is an `AlgoOrder` row (`mode='draft'`, `status='OPEN'`, `engine='manual'`) made by `POST /api/orders/drafts`; that route has no market-hours gate and no broker call, so a draft is created with every segment closed. The entry price is one shared pure resolver, [draftPricing.js](../../frontend/src/lib/data/draftPricing.js): fresh WS tick, then the polled quote LTP, then (closed only) the store's last known LTP, then the typed limit; labelled `live LTP` only while the exchange is open, `last LTP` otherwise, null (never 0) when nothing resolves. Submit is enabled the moment Draft is on (the draft branch of `submit()` returns before the depth/idle/validation guards). Tests: `test_orders_draft_issue24.py`, `draftPricing.test.js`, `order_ticket_draft_issue24.spec.js`.
- Invariant: a draft never reaches chase or counts as a working order. `position_busy` counts only `mode='live'` rows, so a draft can never suppress an expiry or agent close; `GET /chases/active` already excludes drafts.

**Sprint 5 Orders and Manual actions (2026-12-24, #25)**
- *Ticket idempotency (GAP-23/75/68):* `POST /api/orders/ticket` and `/drafts` honour `X-Idempotency-Key` ([order_idempotency.py](../../backend/api/routes/order_idempotency.py)); the frontend mints one key per intent ([idempotencyKey.js](../../frontend/src/lib/data/idempotencyKey.js)) inside `placeTicketOrder` and `createDraft`, so every caller is covered. Invariant: one key never places two orders; a failed run frees the key; a deliberate repeat after the grace window is a new key and is never swallowed as a replay. Tests: `test_order_idempotency_2026_12_24.py`, `idempotencyKey.test.js`, `order_ticket_idempotency_key.spec.js`.
- *Held release (GAP-15):* [order_release_gate.py](../../backend/api/algo/order_release_gate.py); invariant: a release never flips a row to OPEN while its exchange is closed. Test: `test_order_release_gate_2026_12_24.py` (conftest pins the gate open for every other release test).
- *Operator surfaces (GAP-08/22/25/43/55/70/71):* admin snapshot target guard (`admin_snapshot_guard.py`), CLI session-roll gate (`pnl_sync_guard.cli_session_roll_refusal`), schedule edit guards (`exchange_schedule_guards.py`), `fire_at_time` save warning (`agents_fire_at.py`). Tests: `test_admin_snapshot_guard_`, `test_pnl_cli_session_roll_`, `test_exchange_schedule_edit_`, `test_agent_fire_at_warning_` (all `_2026_12_24.py`).

## Hard rules (summary, moved from CLAUDE.md 2026-12-26)

Read these before touching this area; the sections below hold the full mechanism and tests.

- *One quote store, order data first (2026-12-31)*: API routes read broker quotes/depth through `backend/api/helpers/quote_gateway.py`, never a private cache beside it. Order data (chain quotes, ticket depth, spread check and gate) uses `order=True`/`order_quote`: it never joins a screen call, its live read goes through `order_read` (chase too), the gate reuses at most a 3s two-sided quote and fails closed. Chase pricing never reads the store.
- *Account pre-selector freeze*: never call a function that reads `localStorage`/a non-store singleton from inside `$derived`/`$effect` — bridge through a real Svelte store (or `$state`) so the dependency is tracked.
- *Basket leg tagged to a stale account after switching account*: an effect inside a mounted-but-hidden component never writes shared account state, and a basket leg is matched and tagged by the account it was staged under.
- *ChaseCard header-drawer column floors on mobile*: a grid track may not squeeze its content past legibility. Overflow scrolls instead.
- *Chase, Draft and Hedge are disabled, never hidden, while the*: while Draft is on, Chase is displayed inert and never unmounted. Draft and Hedge are never both on, and neither control is hidden by the other, only disabled.
- *Order pill never showed or updated its limit price*: a zero or missing average price is never a fill price. An OPEN order displays its live limit.
- *Order price tick-rounding*: tick-snap results are always rounded to the tick's own precision before transmission to broker.
- *Order-lifecycle races*: admin reconcile (`orders.py:list_active_chases`) is exempt from the final-status guard, because it is the repair path that corrects stuck rows from broker truth.
- *Cancel paths must call chase's `mark_killed()`*: any operator-initiated cancel — UI, agent DO-action, or CLI — must call `mark_killed()` so chase never re-places a genuinely cancelled order.
- *Chase live attempts, broker cancel throttling, superseded-ro*: a chase's `attempts` reflects the in-flight cancel-and-replace, and a superseded broker order must never render as an independent open order while its own cancel is pending. Any operator …
- *Chase robustness round 2*: a chase never finalizes an order whose broker fate it cannot confirm. A bound value written by several component instances must be written only once its writer holds real data.
- *Chase Kill lifecycle*: a Kill response never reports success for an unconfirmed cancel. A Kill never writes a terminal status while a chase still owns the row. Deploy coupling: `fa70a893` requires `6ba6936e`; …
- *Order reconcile consolidated onto one accessor; periodic ord*: a reconcile never resolves an order to `UNFILLED` on a missing or empty broker response.
- *One position gate (#224)*: before an agent close (plain or held), chase-close, place-order (and its hedge leg), expiry staging or a held release, `order_inflight.position_busy` / `claim_or_refuse` is asked for the exact contract (account, exchange, symbol, product), side-free. A live-mode HELD, OPEN or CANCEL_FAILED row holds it; an unreadable check holds it too. So does a fill on the contract at or after the time the acting side read its position book (less the 30s cache). A refusal places nothing, is logged `action_skipped`, audited and alerted once. One rule decides the fire (`agent_engine_refusal`): if nothing else in it ran or placed anything, the latch, cooldown, one-shot (and preamble claim) are given back and the whole chain retries; if anything did, the fire stays consumed and an urgent "not retried, act manually" alert names the refused action and holder. A cancel earlier in the same chain frees the contract only when the order book, read within 10s, shows it cancelled with nothing filled. No takeover. Restart recovery of a row's own order does not ask. A new order path must ask.
- *Chase correctness*: restart and abort paths never guess broker fate. The circuit breaker counts only real rejections.
- *Multi-leg basket submit must not close the SymbolPanel modal*: a `SymbolPanel` host's `onSubmit` must never assume "called once" — basket submits call it N times, and closing on the first call truncates the UI mid-placement even when every leg succeeds.
- *Qty +/- stepper on a staged basket pill removes the leg at z*: a route that reduces a staged leg to zero removes it. No staged leg sits at qty 0 with its minus disabled.
- *Order submission gated on market depth; chase classifies rec*: margin, insufficient-funds, RMS, risk and permission rejections are never recoverable, even when the message also mentions price; `_CH_NON_RECOVERABLE_REJECTION_HINTS` is checked first.
- *Fan-out actions (`cancel_all_orders`, `chase_close_positions*: omitting role/user entirely is a complete no-op — every already-saved agent using `scope='total'`/`'account'` behaves identically to before this change.
- *Verified-intent propagation*: a claimed `intent="close"` must be verified ONCE and propagated, never re-read raw downstream.
- *Dhan/Groww margin-shortfall gate was structurally inert; clo*: an absent margin field is `None`, never `0`. A margin gate that reads `0` for missing data is not a gate. Dhan/Groww stay log-only until the operator flips the setting after confirming real …
- *Lot/contract oversize guards*: a broker payload carries a clean lot multiple in the broker's wire unit, and any adapter that does not convert must still validate. Full history, including the removed `modify_gtt` ceiling: …
- *Fill bookkeeping completeness*: filled_quantity must be written whenever a row transitions to FILLED, copied from the row's own contracts quantity, and status-display predicates must recognize both broker (COMPLETE) and …
- *A FILLED row carries what traded (2026-12-31, #212)*: for a chased row, when every order of its chain is read, ended and counted in contracts, they add up to less than `quantity`, and the chain is proven complete (today's row, current order COMPLETE, every chain order tagged `rq-<id>`, no other order with that tag traded or working; ids can be lost, so the chain alone is no proof), `quantity` and `filled_quantity` are reduced to that sum and alerted (`orders_partial_fill.trim_to_traded`). It never goes below a recorded or booked fill, and any doubt keeps the row quantity. A chain order missing from today's book, or a replaced one still live, alerts. Restart and HALT recovery replace only an order the chase or recovery cancelled (its id is in the superseded list). One already cancelled, rejected or expired any other way settles the row with an alert; an unreadable or unconfirmed state places nothing and alerts once per row. Whenever the row's own order is over, or it has no id (including a released hold on its stuck-OPEN retry), recovery first reads the account book fresh for another order tagged `rq-<id>`, that is working or has a fill (one with another symbol or side places nothing and alerts), and recovers that one instead (no lookup when recovery itself cancelled the own order). Every chased row gets `next_attempt_at` before its first placement; recovery of a row with no saved id checks a close against the position, also at boot. Boot recovery leaves a row under 120s old to the 30s deferred sweep, and a released close with no id to the stuck-OPEN retry alone (`left_to_a_sweep`). An abandoned ticket chase (confirm timeout or placement error) persists a kill intent. Recovery cancels the late order of a killed row, or alerts (`stop_late_order`). (#222) It also alerts when the row's saved order is not in the book, or when nothing tagged shows and the book cannot prove nothing rests (an untagged broker, even with the own order ended). One alert per row lists everything found and unproven. `/internal/accounts` types an account with no recorded type from its connection class, never a Kite default. A row proven to have no order and that never had one (no id, no superseded ids, no fill) is settled REJECTED and alerted (`never_sent`), except an agent close (`intent=close` with an `agent:` source, written by `close_position` / `chase_close_positions`) or an expiry close, which resumes behind the position check. Ticket and basket rows carry the manual agent's `agent_id`, so that field never qualifies a row. A released repeated-rejection hold that is not a close is never retried as one: the stuck-OPEN retry places nothing and alerts. The no-id REJECTED reconcile uses the same positive account type (`_known_broker_id`). A released close hold's order found this way is saved with close intent (a released repeated-rejection hold keeps its own) and left to the 30s deferred sweep; the active-chases route does the same for a chased or released row it adopts by tag (`hand_to_recovery`). Recovery of an expiry close keeps its tier and rejection-hold fields (`recovery_config`). an unproven answer there is retried on the next stuck-OPEN pass. It places nothing and alerts when the book is unreadable, shows more than one, or cannot prove there is none: the own order shows no tag, or with no id the account is not positively known to be Kite (the Kite default for an unknown type is no proof) or the row is from an earlier day. Recovery marks the row chase-active before its cancel, re-reads it just before relaunch, and stops if it is no longer OPEN or carries a kill mark or intent. The quantity is never lowered for Dhan or Groww: their order books carry no tag, so the proof cannot hold there. Manual cancel and cancel-all reconcile and book their part fills after all cancels are sent, in the background (`settle_cancelled`); an unreadable order book after a cancel alerts. A chase that cannot convert an MCX fill count (lot size not loaded) never re-places.
- *Post-fill position freshness*: post-fill position refresh must invalidate both raw broker-cache and route-level cache, and must thread an explicit force-refresh flag through the conn-service to bust its own TTL; …
- *Lot-size guards (2026-12-15)*: a close is never hard-blocked by an unresolved lot size (warning only); an open is never sized from a client-supplied `lot_size_hint`.

## 2026-12-24 - chase numbers have one authority (#43)

`chase_tiers.build_chase_config()` is the single accessor every chase path uses: manual ticket (`_live_chase_config`), agent place_order and close actions (`actions_live`), the order sweep (`_chase_default_cfg`) and the expiry engine. The three admin settings (`algo.chase_interval_seconds`, `algo.aggression_step`, `algo.max_attempts`, plus `algo.chase_rejection_backoff_seconds`) define the 'med' tier; 'low' and 'high' are the settings scaled by their fixed ratios to 'med' (interval x1.5 / x0.5, step x0.5 / x2.5, attempts x1.5 / x0.5). With default settings this reproduces the old table exactly (30/0.05/30, 20/0.10/20, 10/0.25/10), so nothing changes until the operator edits a setting; an edit then moves every path and the hold auto-release floor (`order_hold._floor_minutes_for_tier`). A MALFORMED aggressiveness is 'low' for every caller; an ABSENT one stays the caller's own default (ticket 'low', agent action 'med'). `ChaseConfig`'s dataclass defaults are only a last-resort copy, pinned equal to the 'med' row by test. Only the ticket path stamps `cfg.level`. Tests: `test_chase_settings_single_accessor_2026_12_24.py`.

## 2026-12-25 - order status never drifts from the broker (#56)

Invariants (tests named `*_g<N>_2026_12_25.py`, plus `test_order_book_stale_g17`):
- A row with no broker id is never rejected on a timeout alone: it is looked up by its tag (`rq-<AlgoOrder id>`), adopted if found, rejected only when the book was readable and the tag is absent after 180 s; a chase place-timeout clears the row's broker id and tags every placement.
- Absence of the tag proves nothing unless the book can show it (#169): a loaded Kite account, read live (market open, account not in `stale_accounts`), row created today (IST). Otherwise the row stays OPEN. Every broker placement, basket non-chase legs included, is tagged `rq-<row id>`. Timeout or transport-shaped errors are never a refusal (`orders_row_notify._is_definitive_refusal`).
- A cancel that cannot be confirmed is never final: non-recoverable or max-attempt chases with a failed cancel mark `chase_cancel_failed`; startup recovery re-reads the broker several times; an unconfirmed kill persists a kill intent that recovery respects.
- FILLED always books price, time and `filled_quantity` (VWAP across attempts via `_CH_FILL_BOOK`); a partial fill on a cancelled or rejected order is booked; a modify rewrites the row after the replacement is placed; every FILLED goes through `orders_fill_hook.on_row_filled` (ledger, take-profit, refresh).
- A superseded broker order id never drives a status write from a postback; postback verification errors schedule a follow-up read; order-path tasks use `spawn_retained`.
- Closed hours: a past-session OPEN row is read by id and reconciled (`order_tail_sweep`); the UI shows a notice for any still-OPEN past-session row and for accounts whose fetch failed (last snapshot kept, `stale_accounts`).
- Setting `orders.postback_require_token` (default off) makes Dhan and Groww postbacks fail closed without a configured token.

Smaller items of #56 (one commit each, tests `*_2026_12_26.py`):
- [x] Kite COMPLETE with no price: fill price estimated from broker truth, else `trade_fills` VWAP (marked `[est-fill-price]` in `detail`), then ledger and `on_row_filled` run; 0 is never booked (`orders_fill_price.py`).
- [x] External cancel: a broker-side CANCELLED the chase did not request ends the chase as CANCELLED (no replacement); EXPIRED still re-places (`chase_poll._ch_poll_handle_cancelled`).
- [x] Cancel route (DELETE /orders/{id}): a failed broker cancel marks nothing killed (HTTP 400, row untouched); a successful one marks the broker id AND the algo-order id (a chase that already replaced the id stops). Also fixed the exchange lookup (unbound `async_session` name swallowed by try/except, so the exchange never reached the broker cancel).
- [x] Blocking broker calls on the event loop: `place_order` (ticket + take-profit), `modify_order` and `cancel_order` in `orders.py` / `orders_place.py` now run via `asyncio.to_thread` (chase_broker functions already ran through `_run`; the order-book fetch already uses a pool).
- [x] WS per-client queue overflow: one WARNING per client per episode, producer never blocks, and the next frame to that client is preceded by a resync marker (`performance_updated` with `resync: true`, the event every page already refetches on) (`routes/ws.py`).
- [x] Postback fallback row match: quantities compared in the same unit (`orders_fallback_qty.py`): a Kite MCX/NCO postback quantity is lots, matched on `qty * lot_size`; unknown lot size never matches a commodity row; other brokers keep the either-unit match.
- [x] Groww orphan rows: the postback has no account; it is resolved only when exactly one loaded account belongs to that broker (`orders_orphan_account.py`). With several accounts it stays the broker-id placeholder (a guess could attribute a fill to the wrong account); no order-id lookup exists because `trade_fills` stores only masked keys.
- [x] UI algo feed cap: the orders page asks for 300 algo rows (`ALGO_FEED_LIMIT`, backend caps at 500) instead of 100 and, when the feed comes back full, the Algo Orders header carries an `InfoHint` "Showing the last 300 algo orders; older ones are not listed" (`OrderBook.svelte`; no static count line) (`ordersNotice.js`, `marketDataStores.svelte.js`). The LogPanel Order tab and the fill pollers keep their 100-row recency windows.

## Held orders are releasable from every view (#170)

Release / Cancel sit on the Held orders box, on each HELD order card and in the card window ([HeldRowActions.svelte](../../frontend/src/lib/order/HeldRowActions.svelte); the card and window confirm first). On /orders, full screen makes the activity card the overlay (Held orders, then the order book); `OrderBook`'s own `.fs-card-on` must not be a second fixed layer there, or it covers the box. Test: `frontend/e2e/held_release_cards.spec.js`.
- Invariant: a failed `/held/` load shows a notice, never an empty box that reads as "nothing held".
- Invariant: a HELD row always has a visible Release and Cancel. Release re-reads the live position (uncached per-account read) and refuses or resolves a flat, flipped or stale position; it does not look at other working close orders.

- A live order sent as a close that the position no longer backs is refused (`orders_close_guard`): 409 on `/ticket`, a per-leg error on `/basket`, so the other legs still go (#191); a chase fill announces itself like a postback (`chase_terminal._ch_announce_fill`).

- Manual live orders need confirmation (`routes/orders_confirm.py`): a repeat of the manual order placed just before it today (same account, symbol, side; not if that one was rejected, cancelled or unfilled; positions and older or agent orders are never compared), or an opening option order with a wide spread, gets 409 `needs_confirmation` until `confirm_repeat` / `confirm_spread` is sent. Ticket, basket and held release; not agents or chase re-quotes.

**Order action bar — one figure, always before Submit** — `SymbolPanelFooter` is the one bar on every tab: order line, cash / margin, message, Cancel (modify), Submit; pinned (`.oes-actionbar`) with the staged legs.
- One view shape, `lib/order/orderMargin.js` (`marginView`): `idle` (a sentence saying why), `computing`, `value`, `short` (by X), `unavailable`. Never a blank, a 0 standing in for a missing figure, or the previous figure after an input change. A message is added beside the figure, never in place of it.
- Legs staged: the bar describes the basket (Submit places it from any tab). One leg asks `/orders/preflight` (same figures and blockers as the ticket); two or more ask `/orders/basket/margin`, with Available taken from the account's funds row.
- Known backend gap: `/orders/basket/margin` reads Kite-shaped `final.total` only, so Dhan / Groww multi-leg answers 0 (shown as unavailable); its `available` is `initial.available.cash`, which is not the margin figure; it is admin-only (a trader's multi-leg basket reads unavailable).
- Tests: `frontend/e2e/order_action_bar.spec.js`, `frontend/src/lib/__tests__/data/orderMargin.test.js`.

**Ticket while the exchange is closed** — `fetchClosePrice` (`lib/data/closePrice.js`, the closed-gated `/quote/batch` route) prices the LTP, the default limit, the estimate and the saved draft; the depth quote's LTP is only the fallback when no price is stored. A draft asks no broker: premium orders show price x quantity, margin orders "Draft: no margin check". Unknown F&O lot size stays 0 (never 1) and Submit refuses it. Test: `frontend/e2e/closed_market_draft.spec.js`.
