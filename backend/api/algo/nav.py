"""
NAV calculation — firm-level daily aggregate.

NAV = Σ by_account[account]["nav"]   — EACH account's own, correctly
                                        chosen per-account formula (see
                                        below), summed across every
                                        funded account.

KITE REAL-CASH NAV FIX (2026-12-03 — CURRENT formula for a Kite
account; SUPERSEDES the "COVERED account" bullet of the 2026-11-30
section below, which is kept, unedited, purely as incident history):

  Two confirmed, live, real-money defects in the 2026-11-30 "v5"
  formula for a COVERED (today: Kite) account:

    Defect A — v5 substituted real cash for the Console-synced
    `cumulative_realized_pnl` figure. Those are NOT the same number:
    cash also reflects deposited capital, holdings cost, and premium
    still owed on open shorts, none of which `cumulative_realized_pnl`
    captures. Live-verified exact gap on ZG0790 (2026-12-03): the v5
    formula under-stated NAV by ₹6,49,212; on ZJ6294 by ₹2,91,707.

    Defect B — Kite always reports `realised = 0` on every row. When a
    position closes same-day, its P&L stays entirely in `unrealised`
    (confirmed live: ZJ6294's closed GOLD26DEC125000PE, qty 0,
    `unrealised = +3,23,900`, `realised = 0`). v5 counted `unrealised`
    only for OPEN (`quantity != 0`) rows and `realised` only for
    CLOSED (`quantity == 0`) rows — so that closed row contributed
    NOTHING to NAV, invisible until the next (often-stale) Console
    sync backfilled it.

  CORRECTED formula, Kite accounts ONLY (selected via `broker_kind ==
  "kite"`, resolved per account by `_resolve_broker_kind_for_account()`
  — NEVER by `broker_pnl_history` coverage; see that function's own
  docstring for why coverage is the wrong key once
  `cumulative_realized_pnl` no longer drives `nav` for any account):

      nav(kite_account) = holdings_mtm
                         + kite_positions_mtm   (_positions_kite_mtm_from_df)
                         + kite_cash            (_funds_kite_cash_from_df)

  `kite_cash` = `opening_balance − option_premium` — the SIGN-FLIPPED
  sibling of the pre-fix `cash_total` (`opening_balance +
  option_premium`, which stays unchanged for every account's
  informational `cash` field and the Dhan/Groww formula below).
  Confirmed live 2026-12-03: `util option_premium` equals MINUS
  today's net option premium cash flow exactly — subtracting it
  restores today's real premium receipt/payment into `opening_balance`
  (this morning's cash, before today's premium flow).

  `kite_positions_mtm` classifies each row via the existing
  `parse_tradingsymbol()` parser (never a second regex):
    - option (`kind == 'opt'`): `quantity × last_price` — the row's
      open market value, for ANY quantity, including a same-day-
      closed `quantity == 0` row (which correctly contributes 0 — its
      exit premium is already in `kite_cash` via the sign flip above;
      adding the row's `pnl` on top would double-count it — this is
      the exact point where an earlier draft of this fix, modelled on
      the task's own hand-worked "qty×LTP PLUS pnl" sketch, was wrong
      and had to be corrected after live reconciliation against
      ZJ6294's real numbers).
    - everything else (futures, or any row the parser can't classify):
      `_kite_nonoption_term()` — see that function's own docstring for
      the full UNVERIFIED-but-IMPLEMENTED (2026-12-04) futures-
      settlement assumption: an overnight-carried leg
      (`overnight_quantity != 0`) uses today-only M2M (`m2m`/
      `day_change_val`), a same-session leg uses `pnl`. Does NSE/MCX's
      daily cash settlement of futures MTM separately touch
      `opening_balance` for a carried position's prior-day move? Not
      resolved either way by 2026-12-03's live data — both Kite
      accounts' only two futures rows were opened same-session, where
      `pnl == m2m == day_change_val`, so this choice did not move that
      day's reported numbers. See the dated CLAUDE.md entry for the
      diagnostic that settles it (and the corrected per-outcome
      action table — an earlier version of that diagnostic here was
      itself wrong and has been replaced).

  `cumulative_realized_pnl`/`cash_flows_net` are now PURELY
  INFORMATIONAL for every account (never load-bearing for `nav`) — see
  `_nav_account_row()`'s own docstring. `nav_formula` keeps the SAME
  two string values ("v5" / "v4_fallback") the 2026-11-30 fix
  introduced, so no downstream route/test consumer that branches on
  that string needs to change; only `"v5"`'s MEANING changed.

  `by_account[acct]` also carries `nav_cash`/`nav_positions` (2026-12-04
  addition) — the exact two terms THIS row's `nav` was built from
  (Kite: `kite_cash`/`kite_positions_mtm`; non-Kite:
  `cash`/`positions_mtm_v4`), so `nav == nav_cash + nav_positions +
  holdings_mtm` holds universally. The pre-existing `cash`/`pos_m2m`
  informational fields do NOT sum to `nav` for a Kite row anymore —
  known frontend consumers of that older assumption
  (`PerformancePage.svelte`'s NAV grid,
  `pulseColumns.js:mkNavBreakdownCols()`) have NOT yet been updated to
  read the new fields — see the dated CLAUDE.md entry.

  Before/after reported below is computed on the raw margins/positions
  rows captured by a live prod probe on 2026-12-03, BEFORE this fix
  was written — it is not yet independently re-observed post-deploy:
  ZG0790 ₹1,11,19,348.68 → ₹1,17,68,560.85; ZJ6294 ₹87,01,762.51 →
  ₹89,93,469.50 (unaffected by the 2026-12-04 futures refinement —
  both accounts' futures rows were opened same-session that day).

  Dhan/Groww (`broker_kind != "kite"`) formula is UNCHANGED, byte-
  identical to the 2026-11-30 "UNCOVERED account" bullet below.

PER-ACCOUNT FORMULA CHOICE (2026-11-30, operator-approved — kept as
incident history; the "COVERED account" bullet below is SUPERSEDED by
the section above for which formula a Kite account actually uses — the
"UNCOVERED account" bullet is still exactly correct and still governs
every non-Kite account today):

  • COVERED account (real `broker_pnl_history` coverage exists — today:
    Kite accounts) uses the v5 formula, cash EXCLUDED:

        nav(account) = holding.cur_val
                      + position.unrealised (qty != 0)
                      + cumulative_realized_pnl(account)
                      + cash_flows_net(account)

  • UNCOVERED account (no `broker_pnl_history` coverage at all, a mask
    collision, or the coverage query itself failing this cycle — today:
    every Dhan/Groww account) uses the OLD v4 formula, cash INCLUDED,
    VERBATIM:

        nav(account) = (cash_sod + option_premium)
                      + (position.unrealised (qty != 0) + position.realised)
                      + holding.cur_val

  Why per-account, not firm-wide: an earlier version of this redesign
  applied the v5 formula to EVERY account, firm-wide, unconditionally.
  For an account with no `broker_pnl_history` coverage, that was a
  REGRESSION relative to v4 — see "Why v5 replaces v4" below for the bug
  v5 fixes, then read this paragraph for the bug THAT fix introduced: v4
  did not lose a closed position's realized P&L for such an account,
  because it already hit real broker cash (`cash_total`); v5-firm-wide
  EXCLUDED that cash from `nav` while having no persistent realized-P&L
  record to fall back to for that account — so the exact loss v5 exists
  to stop losing was, for an uncovered account, lost a SECOND, different
  way. The per-account branch above restores the OLD v4 math, in full,
  for exactly the accounts that have no persistent record to rely on
  instead — see `_nav_account_row()` for the implementation and
  `_fetch_realized_pnl_phase()` for how `covered` is resolved per
  account (including the mask-collision and coverage-query-failure
  edge cases, which are flagged `_UNDERSTATED_TAG`; genuinely having
  no coverage at all is NOT flagged — it is a deliberate, equally-valid
  formula choice for that account, not a degraded state).

Why v5 replaces v4's single `positions_mtm` term, for a COVERED account
(2026-11-30, operator-approved):

  v4's `positions_mtm` term summed `unrealised[qty!=0] + realised`
  (ungated) — the `realised` leg is the BROKER'S own DAY-SCOPED
  realized P&L for that position. Once a position closes and rolls off
  the broker's response the next trading day, that row (and its
  `realised` figure) simply stops being returned — it is not carried
  forward anywhere in the v4 formula EXCEPT implicitly, via the fact
  that it already hit real broker cash, which v4's `cash_total`
  (`cash_sod + option_premium`) captures as a byproduct of cash
  actually moving. Confirmed via live prod data: GOLD26NOV125000PE had
  a running loss of −₹3,53,500 in `daily_book` as of 2026-11-22; by
  2026-11-27 the position closed and the symbol disappeared from
  `daily_book` entirely. v4's `cash_total` already carries that loss
  forward (cash is real), so v4 does NOT lose it — but it does so only
  because `cash_total` happens to track cumulative cash movements, not
  because the formula has an explicit, auditable "cumulative realized
  P&L" term. v5 makes that term explicit and persistent, sourced from
  `broker_pnl_history` (Kite Console / Dhan backfill), rather than
  leaning on cash's incidental memory of it.

  v5 formula, by component:

  • `holdings_mtm` — UNCHANGED from v4 (`_holdings_from_df`). Σ cur_val
    (qty × LTP) across all holdings.
  • `unrealised_live` — the OPEN-positions-only leg of v4's old
    `positions_mtm` (`unrealised[qty!=0]`). The `realised` leg that
    used to live here is DELIBERATELY DROPPED — it is replaced by the
    `cumulative_realized_pnl` term below, which never loses it once
    the position rolls off the broker's response.
  • `cumulative_realized_pnl` — the FIRM-WIDE, NEVER-LOST realized P&L
    per account, computed from `backend/api/algo/pnl_history.py`'s
    `get_accumulated_pnl()` (reused, not reinvented — that function's
    own docstring explains why a bare `SUM(realized_pnl)` would
    double-count a re-pulled month). TODAY's own realized trades are
    folded in from the SAME positions fetch's `realised` column
    (`_positions_realised_only_from_df`), since `broker_pnl_history` is
    synced periodically, never intraday-live. See
    `_fetch_realized_pnl_phase()`'s own docstring for the exact
    coverage/freshness/fallback rules. This term is informational for
    EVERY account (always computed, always returned), but it ONLY
    drives `nav` for a COVERED account — see the per-account formula
    choice above. For an account with no `broker_pnl_history` coverage
    at all (today: every Dhan/Groww account — Dhan has no P&L-statement
    API endpoint at all, and Groww is not synced yet), this term still
    falls back to ONLY today's day-scoped `positions.realised` for
    DISPLAY, but that account's `nav` uses the v4 fallback instead — see
    above. This is a deliberate, equally-valid, currently-permanent
    per-account formula choice for Dhan/Groww today, NOT flagged
    `_UNDERSTATED_TAG` for that reason alone.
  • `cash_flows_net` — a forward-looking placeholder for real investor
    capital deposit/withdrawal tracking. See `_resolve_net_cash_flows()`'s
    own docstring — it ALWAYS returns 0.0 today; there is no real
    deposit/withdrawal ledger data to read yet.

  `cash_total` (the OLD v4 cash term, `cash_sod + option_premium`) is
  STILL COMPUTED and STILL RETURNED at the top level, as an
  INFORMATIONAL AGGREGATE — summed across every account regardless of
  which formula actually drove that account's own `nav`. Inside
  `by_account[...]["cash"]` it is ALSO always informational — but for
  an uncovered account it additionally feeds that SAME account's own
  `nav` directly, via the v4-fallback branch above. This was a
  deliberate choice between "keep cash_total purely informational
  firm-wide" and "repurpose the field firm-wide" (both were offered as
  acceptable by the operator-approved spec) — the per-account branch
  above is the resolution: `cash_total`/`cash` stay informational-only
  at the AGGREGATE and COVERED-account level, while silently also being
  the correct `nav` ingredient for an UNCOVERED account specifically.

Operator framework carried over from v3/v4, UNCHANGED for the two
terms that still apply:

  • Collateral has zero impact on NAV. Pledged stock is the SAME
    stock already counted in holdings.cur_val — including
    funds.collateral would double-count it.
  • Only M2M unrealized gains/losses move NAV via the open-positions
    leg. Holdings contribute cur_val (qty × LTP) — you DO own the
    shares, so the full mark-to-market value is your wealth. Pledged
    shares are already counted via funds.net (haircut collateral), so
    non-pledged holdings are what fetch_holdings returns.
  • Option premium cash flow is NAV-neutral; M2M gain/loss on the
    position is what actually moves NAV (operator principle,
    2026-12-01). Selling an option credits cash with the premium
    received, but that premium is not new wealth — it is cash taken
    in exchange for the position's own liability, which is marked to
    market via `unrealised`/`pos_m2m`, not via the cash itself. So the
    premium received must NOT inflate NAV. Symmetrically, buying an
    option debits cash by the premium paid, but that cash was simply
    converted into a position of equal value at that instant, so the
    premium paid must NOT deflate NAV either. `util option_premium`
    (`_funds_from_df` above) is the mechanism that neutralizes this:
    confirmed live to go NEGATIVE on a net-short book and (by the same
    logic) positive on a net-long book, so adding it to
    `avail_opening_balance` cancels the premium cash flow back out
    before `cash` ever reaches a `nav` formula. Only the position's
    own M2M move from here — a real price change, not the premium
    transfer at entry — is what should change NAV.

LTPs come from the same fallback chain the strategy unrealised
calc uses: KiteTicker tick_map (zero broker quota for subscribed
symbols) → row.last_price. Symbols with no LTP available contribute
0 to the MTM (under-estimate is safer than refusing to compute).

Caller responsibility:
- Pass an active asyncio session (not running on the chase loop
  thread).
- The daily background task (`_run_nav_compute_once`, background.py)
  calls this once per day at the MCX close-settled moment (≈23:45 IST,
  2026-09 fix — previously an inaccurate fixed 16:00 IST that predated
  MCX's own 23:30 close); the operator can also trigger via the admin
  endpoint for ad-hoc recompute / backfill.

SSOT (2026-09 NAV consolidation, carried forward into v5 and its
2026-11-30 per-account correction): this module is the ONLY place the
formula is computed, firm-level AND per-account
(`compute_firm_nav()["by_account"]`). The frontend no longer
maintains a parallel implementation — `GET /api/nav/by-account`
(backend/api/routes/nav.py) returns this module's own `by_account`
breakdown directly. Any future formula revision only needs to change
this file. `by_account`'s `cash`/`pos_m2m`/`holdings_mtm`/`nav` keys are
UNCHANGED in shape from v4 (every existing consumer — the route, the
frontend's `frontend/src/lib/data/nav.js`, `auth.py`'s public
firm-nav route, `investor.py`, `background.py`'s NAV log lines — keeps
working with no caller-side change needed); `pos_m2m`'s MEANING
changed (now `unrealised_live` only, ALWAYS — regardless of which
formula drives that account's `nav`) and `cash`'s role is now DUAL:
purely informational for a covered account, but also the correct `nav`
ingredient for an uncovered account (see the per-account formula choice
above). Three NEW keys — `cumulative_realized_pnl`, `cash_flows_net`
(informational, firm-level and per-account) and `nav_formula`
(per-account only, `"v5"` or `"v4_fallback"`) — are additive: present
in `by_account` (and the first two also at the top level) for any
future consumer, but not read by any pre-v5 route/struct.

AMENDMENT (2026-12-04): "keeps working with no caller-side change
needed" above is true only in the narrow sense of key/shape
compatibility (no KeyError). It is NOT true in the sense of "still
displays a correct NAV breakdown" — at least two frontend consumers
(`PerformancePage.svelte`'s NAV grid, `pulseColumns.js:
mkNavBreakdownCols()`) render `cash + pos_m2m + holdings_mtm` as a
visual explanation of `nav` for a Kite row, and that no longer sums
correctly post-2026-12-03 (the row's real breakdown is `nav_cash +
nav_positions + holdings_mtm` — see `_nav_account_row()`'s own
docstring). This was NOT fixed as part of the Kite real-cash NAV fix
(frontend is out of that fix's domain) — see the dated docs/reference/nav-pnl.md entry
for the required frontend-agent follow-up.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Optional

import polars as pl

logger = logging.getLogger(__name__)

from backend.api.algo.nav_frames import (  # noqa: F401 — re-exported facade names
    _funds_from_df,
    _funds_kite_cash_from_df,
    _funds_null_cash_accounts,
    _positions_legs_from_df,
    _positions_from_df,
    _positions_unrealised_only_from_df,
    _positions_realised_only_from_df,
    _kite_nonoption_term,
    _positions_kite_mtm_from_df,
    _resolve_qty_col,
    _row_ltp,
    _ltp_or_cv_fallback_sum,
    _ltp_fallback_sum,
    _holdings_from_df,
    _UNDERSTATED_TAG,
    _substitute_degraded_frames,
    _merge_accounts,
    _accumulate_by_account,
)
from backend.api.algo.nav_phases import (  # noqa: F401 — re-exported facade names
    _recover_missing_margins_accounts,
    _fetch_funds_from_cache,
    _fetch_funds_from_broker,
    _fetch_positions_from_snapshot,
    _fetch_positions_phase,
    _resolve_net_cash_flows,
    _count_missing_trading_sessions,
    _rpp_colliding_masks,
    _rpp_resolve_account_total,
    _nav_account_row,
)



#: account -> broker_accounts.broker_id, refreshed by `_resolve_conn_keys()`
#: (the DB row is authoritative; the registry default "zerodha_kite" is
#: indistinguishable from a real Kite id, so a cold registry could route a
#: Dhan/Groww account onto the Kite NAV formula).
_DB_BROKER_IDS: dict[str, str] = {}


def _broker_kind_from_id(bid: str) -> str:
    bid = (bid or "").lower()
    if "dhan" in bid:
        return "dhan"
    if "groww" in bid:
        return "groww"
    return "kite"


def _resolve_broker_kind_for_account(acct: str) -> str:
    """Normalise `backend.brokers.registry._broker_id_for(acct)` (the
    codebase's one canonical, DB-backed broker-identity resolver — see
    that function's own docstring for its resolution order) into the
    same three-bucket vocabulary `broker_apis._broker_kind()` already
    uses: `"kite"` / `"dhan"` / `"groww"`.

    2026-12-03 Kite real-cash NAV fix (see nav.py module docstring):
    the per-account formula choice below is now keyed on broker
    IDENTITY, not on whether `broker_pnl_history` happens to have a
    synced row for that account (`covered`, as the pre-fix version of
    this module did). Keying on coverage would have silently applied
    the Kite-specific formula (sign-flipped premium, `qty × LTP` for
    options) to any OTHER broker that later gains a Console-style P&L
    sync — those brokers' raw margins/positions field semantics are not
    guaranteed to match Kite's, so that formula must stay Kite-only by
    construction, never by an incidental data-coverage fact.

    Best-effort — any resolution failure (cold registry, DB
    unreachable) defaults to `"kite"`, matching `_broker_id_for()`'s own
    documented step-3 default ("every account today is Kite"); this
    mirrors `broker_apis._broker_kind(broker)`'s identical default for
    a `None` broker.
    """
    db_bid = _DB_BROKER_IDS.get(acct)
    if db_bid:
        return _broker_kind_from_id(db_bid)
    try:
        from backend.brokers.registry import _broker_id_for
        bid = _broker_id_for(acct) or ""
    except Exception:
        return "kite"
    return _broker_kind_from_id(bid)



async def _resolve_conn_keys() -> list[str]:
    """Return known broker account keys, falling back to conn_service when local is empty.

    2026-11-20 fix (F9 — live incident: ZG0790 was `is_active=False` for
    most of a day, and NAV silently omitted it entirely — not flagged
    understated, just absent, because this function only ever read
    conn_service's/`Connections()`'s CURRENTLY-ACTIVE registry, which
    excludes a disabled account by construction). This function's
    result (`expected_accounts`) feeds `_recover_missing_margins_
    accounts()` (via `_fetch_funds_phase`), the ONE phase with a fully
    reliable "expected but never seen" detector (see that function's
    own docstring for why margins specifically is boundary-agnostic
    here, unlike positions/holdings). A disabled account never even
    being IN `expected_accounts` meant that detector could never flag
    it — "missing-vs-zero" only works when the account is expected in
    the first place.

    Fix: union the live registry with EVERY row in the `broker_accounts`
    DB table, active or not — mirroring the existing missing-vs-zero
    convention this file already applies to individual fields (see
    `_UNDERSTATED_TAG`'s own docstring): a known account that
    contributes no data is a genuine gap, not a confirmed-empty leg,
    regardless of whether it happens to be disabled right now. The DB
    read is best-effort — any failure (DB down, import error) degrades
    to the pre-fix registry-only behavior rather than raising, since a
    best-effort "catch more gaps" check must never itself become a new
    way for NAV computation to fail.
    """
    from backend.brokers.connections import Connections
    keys = list(Connections().conn.keys())
    if not keys:
        from backend.brokers.client import is_cutover_on
        if is_cutover_on():
            from backend.brokers.client.remote_broker import list_remote_accounts
            keys = [r["account"] for r in list_remote_accounts() if r.get("account")]
    try:
        from backend.api.database import shared_async_session
        from backend.api.models import BrokerAccount
        from sqlalchemy import select as _select
        async with shared_async_session() as _sess:
            pairs = (await _sess.execute(
                _select(BrokerAccount.account, BrokerAccount.broker_id)
            )).all()
        rows = [a for a, _b in pairs]
        # Authoritative broker identity for the NAV formula choice
        # (`_resolve_broker_kind_for_account`) — see nav-pnl.md.
        for _a, _b in pairs:
            if _a and _b:
                _DB_BROKER_IDS[str(_a)] = str(_b)
        db_keys = [str(a) for a in rows if a]
        merged = list(keys)
        for k in db_keys:
            if k not in merged:
                merged.append(k)
        return merged
    except Exception as exc:
        logger.warning(f"nav: _resolve_conn_keys DB cross-reference failed ({exc}) — "
                        f"falling back to live-registry-only accounts")
        return keys


async def _resolve_inactive_db_accounts() -> list[str]:
    """Return every `broker_accounts.account` with `is_active = False`.

    2026-11-20 fix (F9, second half — advisor-driven correction; live
    incident: ZG0790 was `is_active=False` for most of a day). The
    `_resolve_conn_keys()` fix above closes the gap for MARGINS only
    (the one leg with an unambiguous "expected but never seen"
    detector — see `_recover_missing_margins_accounts`'s own
    docstring). Once that margins leg has a real LKG for a disabled
    account (the realistic post-F4 steady state — `_preload_db_lkg_
    cache` now covers `kind='funds'` too), the account is correctly
    merged into `accounts_in`, so a bare "is this account present at
    all" check can no longer tell positions/holdings are silently
    missing for it.

    This function closes THAT gap directly, keyed on `is_active`
    rather than on any registry-vs-DB diff: a disabled account is
    categorically never attempted by `fetch_positions()`/
    `fetch_holdings()` (conn_service's registry does not even contain
    it), so its positions/holdings legs are UNKNOWN, not a confirmed
    zero — this is the same distinction `_recover_missing_margins_
    accounts`'s own docstring draws for margins, applied here to the
    two legs that have no per-account presence signal of their own.

    Deliberately keyed on the DB's own `is_active` column, NOT on a
    diff against `Connections().conn`/`list_remote_accounts()`: the
    live registry can legitimately be transiently empty (e.g. a UDS
    blip during a conn_service restart — see
    `_loaded_accounts()`'s own `_last_known_remote_accounts` fallback
    comment), and a registry-diff-based check would then flag EVERY
    account as understated, not just the genuinely disabled one.
    `is_active` is a stable DB fact, not a live-registry snapshot.

    Best-effort — any failure (DB down, import error) degrades to an
    empty list, same fail-safe convention as `_resolve_conn_keys()`.
    """
    try:
        from backend.api.database import shared_async_session
        from backend.api.models import BrokerAccount
        from sqlalchemy import select as _select
        async with shared_async_session() as _sess:
            rows = (await _sess.execute(
                _select(BrokerAccount.account).where(BrokerAccount.is_active.is_(False))
            )).scalars().all()
        return [str(a) for a in rows if a]
    except Exception as exc:
        logger.warning(f"nav: _resolve_inactive_db_accounts failed ({exc}) — "
                        f"skipping the disabled-account understated check this cycle")
        return []



from backend.api.helpers.snapshot_gate import (  # noqa: E402  shared gate (SSOT)
    funds_same_trading_session_as_now as _funds_same_trading_session_as_now,
)


async def _fetch_funds_phase(
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]] = None,
    expected_accounts: Optional[list[str]] = None,
    kite_cash_by_account: Optional[dict[str, float]] = None,
) -> float:
    """Fetch margin data and return cash_total; mutates accounts_in and errors.

    Market-hours gate (2026-12-13 fix — confirmed live incident, exact
    numbers in CLAUDE.md's "Fix 4" / weekend-NAV-move writeup): a cold
    `peek("funds")` alone used to fall straight through to a LIVE broker
    call unconditionally whenever closed. That cache is NOT the weekend-
    proof shield it looks like — it carries only a 30s TTL (`routes/
    funds.py:_TTL`), so it naturally goes cold within seconds of market
    close every single night regardless of whether anything ever calls
    `invalidate("funds")` on top of that. The confirmed bug: a Saturday/
    Sunday/holiday call here paired a FRESH (weekend-reset) opening_
    balance/option_premium against the STILL-FROZEN prior-session
    `daily_book` positions batch — moving `nav_daily` on a byte-identical
    book with zero trades.

    Fix, tried in order once `_any_segment_open()` is False:
      1. `peek("funds")` — the normal warm 30s-TTL cache (unchanged).
      2. `peek_stale("funds")` — the SAME key, ignoring its TTL (the
         established "staleness freeze" convention — see `cache.py`'s
         own `peek_stale()` docstring). NOTE: `cache.invalidate()` DELETES
         the entry, so after `invalidate("funds")` (e.g. the 30-min
         `_task_closed_hours_refresh`) there is NO stale value left.
         The funds route's closed-hours path never refills the key from
         the broker across a session boundary (see `funds.py`), so a
         weekend poll cannot seed this cache with weekend-reset margins. Covers the common case: the
         cache merely went cold from ordinary TTL expiry (or
         `_task_closed_hours_refresh`'s 30-min `invalidate("funds")`)
         within the SAME still-just-closed session, and there is a
         recent real value to freeze to instead of re-fetching.
      3. A live broker call — ONLY when `_funds_same_trading_session_
         as_now()` is True (see that function's own docstring) — this
         is what keeps the EXISTING, intended weeknight behaviour
         unchanged: once market closes on a real trading day, the first
         off-hours funds read still safely does ONE live fetch for
         TODAY's own session, matching today's own (still fresh)
         positions. Once the wall clock has moved into a DIFFERENT
         closed session (the weekend/holiday case, OR a cold `_store`
         after a process restart with no stale entry either — a
         restart lands on step 3 exactly the same way a cold-cache
         weeknight read always has, so this is covered too, not a
         separate case) this is False, and the broker is never called.
      4. Otherwise — no cache (warm or stale) and a cross-session closed
         window: this leg is UNDERSTATED (0.0), the SAME "never call the
         broker when closed" convention `_fetch_positions_phase()` /
         `_fetch_holdings_phase()` already enforce unconditionally (see
         their own docstrings) — `write_nav_snapshot()`'s existing
         skip-unless-forced guard then protects the persisted row.

    KNOWN RESIDUAL (flagged, not fixed by this change): the pre-open
    window of a genuine trading day (roughly 08:00 IST until that
    segment's own open, e.g. NSE 09:15/MCX 09:00) also resolves
    `_funds_same_trading_session_as_now()` to True — that calendar day
    IS a real trading day by the pure floor-walk, even though its own
    EOD `daily_book` positions snapshot does not exist yet (the latest
    real snapshot is still the PRIOR session's). So step 3 can still
    fire in that narrow (~1 hour) pre-open window, reproducing a
    SMALLER version of the same exposure. Closing this fully needs a
    check anchored to the real positions-snapshot data itself (e.g. via
    `_positions_snapshot()`'s own resolved batch date), not a pure
    calendar floor-walk — left for a follow-up, flagged explicitly
    rather than silently left undocumented.

    `by_account`, when passed, is mutated in place with each account's cash
    leg (cash + option_premium) — optional so existing callers/tests that
    only need the firm total are unaffected.

    `expected_accounts`, when passed, drives
    `_recover_missing_margins_accounts` — see its docstring for why
    margins needs this boundary-agnostic (attrs-independent) check.

    `kite_cash_by_account` (2026-12-03 fix — optional, additive):
    mutated in place with each account's `cash − option_premium` leg —
    see `_funds_kite_cash_from_df()`'s own docstring. Threaded through
    both the cached and live branches so it is populated identically
    regardless of which path served this cycle's data.
    """
    from backend.api.helpers.snapshot_gate import _any_segment_open
    from backend.api.cache import peek as _peek, peek_stale as _peek_stale
    from backend.api.helpers.funds_persist import prime_funds_cache_from_disk as _prime_funds

    mkt_open: bool = await asyncio.to_thread(_any_segment_open)
    if not mkt_open:
        # Cold cache after a closed-day restart: last persisted response, not a 0.0 cash leg.
        cached_funds = _peek("funds") or _peek_stale("funds") or _prime_funds()
        if cached_funds is not None:
            total = _fetch_funds_from_cache(
                cached_funds, accounts_in, errors, by_account, expected_accounts,
                kite_cash_by_account,
            )
            if total is not None:
                return total
        if await _funds_same_trading_session_as_now():
            return await _fetch_funds_from_broker(
                accounts_in, errors, by_account, expected_accounts, kite_cash_by_account,
            )
        errors.append(
            f"{_UNDERSTATED_TAG}funds: no cached snapshot available and the "
            f"market is closed in a DIFFERENT trading session (weekend/"
            f"holiday) — broker call skipped, matching the closed-hours "
            f"positions/holdings convention"
        )
        return 0.0

    return await _fetch_funds_from_broker(
        accounts_in, errors, by_account, expected_accounts, kite_cash_by_account,
    )



async def _fetch_holdings_from_snapshot(
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]] = None,
) -> float:
    """Compute holdings_mtm when NSE is closed using the holdings route SSOT.

    Delegates to _holdings_snapshot() from holdings.py — the exact same path
    that GET /api/holdings uses in its closed-hours branch. Ensures firm NAV
    and the holdings grid cur_val always agree (true SSOT, no duplicate SQL).
    """
    from backend.api.routes.holdings import _holdings_snapshot
    try:
        snap = await _holdings_snapshot()
        if snap is None:
            # `_holdings_snapshot()` returns None for BOTH "no snapshot
            # exists yet" (legitimately empty) AND "the DB query failed"
            # (per its own docstring — `_query_holdings_snapshot_rows()`
            # catches its own exceptions and returns None) — the two are
            # conflated at the source, indistinguishable here. Flagged
            # via `errors` for visibility, but deliberately NOT tagged
            # `_UNDERSTATED_TAG`:
            #   1. Tagging it would make write_nav_snapshot() skip EVERY
            #      day for a genuinely zero-holdings firm/account
            #      (harmless empty book), not just genuine failures —
            #      the false-positive rate would be too high given the
            #      two cases are conflated.
            #   2. A DB that's actually down at the 23:45 IST write
            #      moment will ALSO fail the write itself (`s.execute`
            #      below raises), which DOES propagate as an exception
            #      out of `write_nav_snapshot()` and hits the existing,
            #      well-tested exception-based retry path in
            #      `_run_nav_compute_once` (background.py pops the
            #      `nav_done` latch on any exception already) — so a
            #      real DB outage still self-heals via that path even
            #      without tagging this specific read as understated.
            errors.append("holdings_snapshot: no snapshot available")
            return 0.0
        total = 0.0
        for row in (snap.rows or []):
            cur = float(getattr(row, "cur_val", 0) or 0)
            total += cur
            acct = str(getattr(row, "account", "") or "")
            _merge_accounts(accounts_in, [acct] if acct else [])
            if by_account is not None and acct:
                by_account[acct] = by_account.get(acct, 0.0) + cur
        return total
    except Exception as exc:
        errors.append(f"{_UNDERSTATED_TAG}holdings_snapshot: {exc}")
        return 0.0


async def _fetch_holdings_phase(
    accounts_in: list[str], errors: list[str], ticker,
    by_account: Optional[dict[str, float]] = None,
) -> float:
    """Fetch holdings data and return holdings_mtm; mutates accounts_in and errors.

    NSE closed → _fetch_holdings_from_snapshot (daily_book via _holdings_snapshot SSOT).
    NSE open   → live broker fetch; cur_val is current during the session.

    `by_account` propagates through both branches — mutated in place with
    each account's holdings M2M leg when passed.
    """
    from backend.api.helpers.snapshot_gate import is_exchange_closed_now
    try:
        if is_exchange_closed_now("NSE"):
            # Positional-arg call preserved exactly (no by_account) when the
            # caller didn't ask for a breakdown — keeps existing call-site
            # assertions (accounts_in, errors) intact in tests.
            if by_account is not None:
                return await _fetch_holdings_from_snapshot(accounts_in, errors, by_account)
            return await _fetch_holdings_from_snapshot(accounts_in, errors)

        from backend.brokers.broker_apis import fetch_holdings
        hold_dfs = await asyncio.to_thread(fetch_holdings)
        hold_dfs = _substitute_degraded_frames(hold_dfs, "holdings", errors)
        total = 0.0
        for df in hold_dfs or []:
            chunk, accts = _holdings_from_df(df, ticker)
            total += chunk
            _merge_accounts(accounts_in, accts)
            if by_account is not None:
                _accumulate_by_account(df, by_account, _holdings_from_df, ticker)
        return total
    except Exception as e:
        errors.append(f"{_UNDERSTATED_TAG}holdings: {e}")
        return 0.0


# ---------------------------------------------------------------------------
# v5: cumulative realized P&L + net cash flows
# ---------------------------------------------------------------------------



async def _fetch_pnl_coverage() -> "tuple[Optional[dict[str, float]], dict[str, Optional[date]]]":
    """Returns `(cumulative_by_masked_account, latest_coverage_end_by_masked_account)`
    from `broker_pnl_history` (`report_type='pnl'` rows) — the two pieces
    `_fetch_realized_pnl_phase()` needs to decide, per account, whether it
    has real historical realized-P&L coverage and how fresh it is.

    `cumulative_by_masked_account` is `None` ONLY when the underlying
    `get_accumulated_pnl()` CALL ITSELF raised (e.g. the local DB is
    unreachable this cycle) — a genuine, transient FETCH FAILURE. This is
    deliberately distinct from `{}` (the query ran fine and returned zero
    groups — the real, current, PERMANENT state for a broker with no
    `broker_pnl_history` sync at all, e.g. every Dhan/Groww account
    today): `_fetch_realized_pnl_phase()` treats `None` as "coverage is
    UNKNOWN this cycle" (every account falls back to the v4 formula AND
    is flagged understated — a real degradation, recoverable next cycle)
    and treats `{}` as "coverage is CONFIRMED absent for every account"
    (every account falls back to the v4 formula with NO understated flag
    — the deliberate, equally-valid per-account formula choice described
    in nav.py's module docstring, not a degradation at all). Collapsing
    these two into one shape (as an earlier version of this function did)
    would make a single transient DB hiccup silently behave exactly like
    a permanent "this broker has no history" state — including skipping
    the understated flag on what is actually a real, if temporary, data
    gap.

    `cumulative_by_masked_account` reuses
    `backend.api.algo.pnl_history.get_accumulated_pnl()` verbatim (called
    with NO account/instrument_type/symbol_root/expiry/broker filter, so
    one call covers every synced account+broker) rather than re-deriving
    a `SUM(realized_pnl)` query here — that function's own docstring
    documents in detail why a bare SUM across every matching row
    double-counts a re-pulled month; its `_pnl_ranked_latest_subquery()`
    dedup ("latest `pull_range_end` wins per (account, segment, symbol,
    expiry, pull_range_start), then sum across the resulting rows") is
    the ONLY correct aggregation and must never be reimplemented a
    second time here.

    `use_local_session=True` is passed explicitly (not left at the
    default) — `get_accumulated_pnl()`'s default resolves through
    `resolve_pnl_history_session_factory()`, which on a DEV branch with
    the cross-DB flag enabled reads PROD's `broker_pnl_history` table.
    NAV must always reflect the account this process's own branch is
    actually running against, never a different branch's table — the
    same reasoning `reconcile_against_daily_book()` already documents
    for its own `use_local_session=True` call.

    `latest_coverage_end_by_masked_account` is a SEPARATE, lightweight
    `MAX(pull_range_end)` query grouped by account — intentionally NOT
    routed through `_pnl_ranked_latest_subquery()`'s dedup machinery,
    because a plain MAX is correct with or without dedup (a duplicate
    row for an already-covered month can only ever share, never exceed,
    the real latest `pull_range_end` for that month) and reusing the
    dedup subquery here would duplicate the exact query shape
    `get_accumulated_pnl()` already runs, for a value that doesn't need
    it. Used by `_fetch_realized_pnl_phase()` to decide whether today's
    day-scoped realised needs to be folded in on top of the historical
    sum (coverage ends before today) or is already included in a
    same-day sync (coverage reaches today or later).

    The TWO queries fail independently and asymmetrically (see the
    `None`-vs-`{}` distinction above): the first query (cumulative sum)
    raising returns `None` for the first element — a genuine fetch
    failure. The second query (freshness) raising is logged but does NOT
    change the first element's shape; it only leaves `latest_end` as
    `{}`, which `_fetch_realized_pnl_phase()`'s per-account resolution
    already treats as "freshness unknown, assume stale" for any account
    that DOES have confirmed coverage from the first query.
    """
    cumulative: dict[str, float] = {}
    try:
        from backend.api.algo.pnl_history import get_accumulated_pnl
        accum = await get_accumulated_pnl(use_local_session=True)
        for (acct, _seg, _itype, _root, _exp), val in accum["groups"].items():
            cumulative[acct] = cumulative.get(acct, 0.0) + float(val or 0.0)
    except Exception as exc:
        logger.warning(
            f"nav: get_accumulated_pnl failed ({exc}) — realized P&L "
            f"coverage is UNKNOWN this cycle; every account falls back "
            f"to the v4 formula and is flagged understated"
        )
        return None, {}

    latest_end: dict[str, Optional[date]] = {}
    try:
        from sqlalchemy import select, func
        from backend.api.models import BrokerPnlHistory
        from backend.api.database import async_session
        async with async_session() as session:
            rows = (await session.execute(
                select(BrokerPnlHistory.account, func.max(BrokerPnlHistory.pull_range_end))
                .where(BrokerPnlHistory.report_type == "pnl")
                .group_by(BrokerPnlHistory.account)
            )).all()
        for acct, max_end in rows:
            latest_end[acct] = max_end
    except Exception as exc:
        # Cumulative sum above may still be good — only freshness is
        # unknown. `_fetch_realized_pnl_phase()` treats a missing
        # latest_end entry as "assume stale" (adds today's realised on
        # top), which risks a rare double-count over silently dropping a
        # real gap — the same "never silently lose realized P&L" bias
        # the rest of this module's design follows.
        logger.warning(f"nav: broker_pnl_history freshness query failed ({exc})")

    return cumulative, latest_end



async def _fetch_realized_pnl_phase(
    accounts_in: list[str], errors: list[str],
    today_realised_by_account: dict[str, float],
    by_account: Optional[dict[str, float]] = None,
    *, today: date,
    expected_accounts: Optional[list[str]] = None,
    covered_by_account: Optional[dict[str, bool]] = None,
) -> float:
    """v5's `cumulative_realized_pnl` term — the NEVER-LOST, firm-wide
    realized P&L per account, the fix for the GOLD26NOV125000PE-style
    defect described in nav.py's module docstring.

    `covered_by_account` (2026-11-30, operator-approved per-account
    formula fix): when passed, mutated in place with each account's
    resolved COVERED boolean — True when that account has real
    `broker_pnl_history` coverage (the v5 formula, cash excluded, is
    correct for it) and False when it does not (the account's `nav`
    must instead use the OLD v4 formula — cash included — computed by
    `compute_firm_nav()` from `positions_mtm_v4_by_account`/`cash_by_acct`/
    `hold_by_acct`; see nav.py's module docstring for why: WITHOUT this
    per-account branch, an account with no realized-P&L history sync
    would permanently and silently lose any realized P&L the moment its
    closed position rolls off the live broker fetch — the exact
    regression this fix exists to prevent). The value returned by this
    function (and written into `by_account`) is ALWAYS populated for
    every account regardless of `covered` — it remains a genuine,
    correctly-computed informational figure (either the real
    broker_pnl_history-backed total, or just today's realised leg) even
    for an account whose `nav` is ultimately driven by the v4 fallback
    instead.

    `expected_accounts` (optional — `compute_firm_nav()` passes the SAME
    `expected_accounts` the funds phase already resolves): a synced
    `broker_pnl_history` record is a PERSISTED DB fact, entirely
    independent of whether today's live broker fetch for that account
    succeeded. Scoping this phase to `accounts_in` ALONE would mean a
    transient full-outage account (margins/positions/holdings ALL
    failed, no LKG anywhere — the account never makes it into
    `accounts_in` at all) silently drops its ENTIRE historical realized
    P&L from NAV too, even though that figure sits safely in the DB and
    has nothing to do with today's broker call. This phase therefore
    iterates the UNION of `accounts_in` and `expected_accounts`, merging
    any account found ONLY via `expected_accounts` into `accounts_in` in
    place (mirroring `_recover_missing_margins_accounts()`'s own
    precedent for the identical reason) so it still gets a proper
    `by_account` entry and `sum(by_account) == nav` keeps holding by
    construction. When `expected_accounts` is not passed (existing
    call-site contract, e.g. direct-call tests), behaviour is unchanged
    — scoped to `accounts_in` only.

    Per account (the iteration set described above, the authoritative
    contributed to so far):

      1. Resolve coverage via `_fetch_pnl_coverage()` (called once, not
         per account). An account's masked form must be UNIQUELY present
         in `cumulative_by_masked_account` — see the mask-collision guard
         below.
      2. COVERED (masked form present, no collision):
         - `max_end >= today` → a same-day sync already reached today;
           the historical sum already includes today's realised, so it
           is used AS-IS (adding `today_realised_by_account` on top would
           double-count).
         - `max_end < today` (the common case — Kite Console sync runs
           periodically, never intraday-live) → the SAME-DAY-FULL-EXIT
           realised leg (from the SAME positions fetch, via
           `_positions_realised_only_from_df` — `realised` summed ONLY
           where `quantity == 0`, NEVER the ungated leg; see that
           function's own docstring for the double-count it specifically
           avoids) is folded in on top of the historical sum. Any
           TRADING SESSION strictly between `max_end` and `today`
           (weekday-only check, `_count_missing_trading_sessions()`) has
           no realized P&L source at all (not covered by history, not
           covered by "today's" fallback — and neither is any PARTIAL
           exit on a still-OPEN position, gated out for the
           double-count reason above) — flagged `_UNDERSTATED_TAG`,
           never silently absorbed. This account is still `covered=True`
           — the gap is in FRESHNESS, not in whether coverage exists at
           all.
         - `max_end` unknown (the freshness query itself failed) →
           treated like `max_end < today` — see `_fetch_pnl_coverage()`'s
           own docstring for why "assume stale" is the safer default
           direction here.
      3. NO COVERAGE AT ALL (no `broker_pnl_history` rows for this
         account's masked form — today: every Dhan/Groww account,
         confirmed via a live prod query; see nav.py's module docstring)
         → `covered=False`. This NO LONGER changes which formula drives
         `nav` for ANY account (that is `_resolve_broker_kind_for_account()`'s
         job alone, since the 2026-12-03 Kite real-cash NAV fix — see
         nav.py's module docstring). `covered=False` here is NOT flagged
         `_UNDERSTATED_TAG` for this reason (2026-11-30, operator-
         approved). This function's own return value for such an
         account is still today's day-scoped realised leg only —
         correct, informational, feeding `by_account[acct]
         ["cumulative_realized_pnl"]` for display only.
      4. COVERAGE QUERY FAILED (the `get_accumulated_pnl()` call itself
         raised this cycle — `_fetch_pnl_coverage()` returns `None` for
         `cumulative_by_masked_account`; see that function's own
         docstring for why this is distinct from case 3) → every account
         is treated as `covered=False`, same as case 3, BUT this IS
         flagged `_UNDERSTATED_TAG` — a genuine, transient fetch
         failure, not a deliberate per-broker choice. This still has no
         effect on which formula drives `nav`.

    Mask-collision guard: `BrokerPnlHistory.account` stores only the
    MASKED form (`mask_account()` is not idempotent and not guaranteed
    injective outside a fully-populated `register_accounts()` registry —
    see that function's own docstring for the ordinal-disambiguator it
    applies once 2+ accounts share a broker-letter prefix). If two
    DISTINCT raw accounts in `accounts_in` mask to the IDENTICAL string
    this cycle (e.g. the registry hasn't been populated yet), there is
    no way to attribute a `broker_pnl_history` row to the correct one of
    them — both are treated as `covered=False` (v4 fallback) AND flagged
    `_UNDERSTATED_TAG` (this is a genuine ambiguity, not a deliberate
    "this broker has no history" choice — unlike case 3 above, case 3
    is never flagged).

    `by_account`, when passed, is mutated in place with each account's
    resolved `cumulative_realized_pnl` value (informational — see
    `covered_by_account` above for which formula actually drives `nav`).
    """
    from backend.shared.helpers.utils import mask_account

    cumulative_by_mask, latest_end_by_mask = await _fetch_pnl_coverage()
    coverage_query_failed = cumulative_by_mask is None
    if coverage_query_failed:
        cumulative_by_mask = {}

    # Union with expected_accounts — see this function's own docstring
    # for why a realized-P&L-history lookup must not depend on today's
    # live broker fetch having succeeded. `_merge_accounts` matches
    # `_recover_missing_margins_accounts()`'s own precedent exactly.
    for _acct in (expected_accounts or []):
        if _acct and _acct != "TOTAL" and _acct not in accounts_in:
            _merge_accounts(accounts_in, [_acct])

    colliding_masks = _rpp_colliding_masks(accounts_in, mask_account)

    total = 0.0
    for acct in accounts_in:
        if not acct or acct == "TOTAL":
            continue
        today_leg = float(today_realised_by_account.get(acct, 0.0) or 0.0)
        acct_total, covered = _rpp_resolve_account_total(
            acct, today_leg, mask_account, colliding_masks,
            cumulative_by_mask, latest_end_by_mask, today, errors,
            coverage_query_failed,
        )
        total += acct_total
        if by_account is not None:
            by_account[acct] = by_account.get(acct, 0.0) + acct_total
        if covered_by_account is not None:
            covered_by_account[acct] = covered

    return total



async def compute_firm_nav() -> dict:
    """Return today's NAV plus the breakdown components — firm-level AND
    per-account. Kite real-cash formula, PER-ACCOUNT, keyed on broker
    IDENTITY (2026-12-03/04 fix) — see nav.py's module docstring's
    "Kite real-cash NAV fix" section for the full rationale, the two
    defects it fixes, and why keying on `broker_pnl_history` coverage
    (the 2026-11-30 design) was itself part of Defect A.

    Per-account branching (the actual fix): each account's OWN `nav`
    contribution uses the Kite real-cash formula (`holdings_mtm +
    kite_positions_mtm + kite_cash`) when `_resolve_broker_kind_for_account()`
    resolves it as Kite, or the OLD v4 formula (cash included, byte-
    identical, unchanged) otherwise — see `_nav_account_row()`'s own
    docstring for the exact two formulas. The firm-wide `nav` is the
    SUM of each account's own, correctly-chosen `nav` — not a separate
    firm-level formula — so `sum(row.nav for row in by_account.values())
    == nav` holds by construction, across BOTH branches at once.

    Shape:
        {
          "nav":                    float,  # Σ by_account[...]["nav"] — see above
          "cash_total":             float,  # INFORMATIONAL aggregate — broker
                                             # cash_sod + option_premium, summed
                                             # across ALL accounts regardless of
                                             # which formula drove their own `nav`
                                             # — NEVER load-bearing for `nav` for
                                             # ANY account, Kite included
          "positions_mtm":          float,  # INFORMATIONAL aggregate — Σ
                                             # unrealised_live (OPEN positions only)
          "holdings_mtm":           float,  # unchanged — Σ holding.cur_val
          "cumulative_realized_pnl": float, # INFORMATIONAL aggregate — see
                                             # _fetch_realized_pnl_phase; never
                                             # load-bearing for `nav` for any account
          "cash_flows_net":          float, # INFORMATIONAL aggregate — always
                                             # 0.0 today, see _resolve_net_cash_flows
          "accounts":        list[str],   # which broker codes contributed
          "errors":          list[str],   # per-account failures (non-blocking)
          "understated":     list[str],   # subset of errors that make "nav" wrong
          "by_account": {
              "<account_code>": {
                  "cash": float,            # informational, see above — does
                                             # NOT sum to this row's own nav
                  "pos_m2m": float,         # unrealised_live only — informational,
                                             # does NOT sum to this row's own nav
                  "holdings_mtm": float,
                  "cumulative_realized_pnl": float,  # informational
                  "cash_flows_net": float,            # informational
                  "nav": float,             # THIS account's own formula — see
                                             # _nav_account_row()
                  "nav_formula": str,       # "v5" or "v4_fallback" — which
                                             # formula produced this row's `nav`
                                             # (STRING unchanged from 2026-11-30;
                                             # "v5"'s MEANING changed 2026-12-03)
                  "nav_cash": float,        # ADDITIVE (2026-12-04) — the real
                                             # cash term this row's nav used
                  "nav_positions": float,   # ADDITIVE (2026-12-04) — the real
                                             # positions term this row's nav used
                                             # nav == nav_cash + nav_positions +
                                             # holdings_mtm, UNIVERSALLY, both branches
              }, ...
          },
        }

    Every pre-v5 key is UNCHANGED IN NAME (callers reading `.get("nav")` /
    `.get("cash_total")` / etc., or `by_account[...]["cash"/"pos_m2m"/
    "holdings_mtm"/"nav"]`, need no SIGNATURE change). The top-level
    `cash_total`/`positions_mtm`/`by_account[...]["cash"/"pos_m2m"]` keys
    are INFORMATIONAL AGGREGATES ONLY — they do not, by themselves, tell
    you which formula drove any given account's `nav`, and for a Kite
    row they do NOT sum to that row's own `nav` at all anymore (use
    `nav_cash`/`nav_positions` for that). `cumulative_realized_pnl`,
    `cash_flows_net`, `nav_formula`, `nav_cash` and `nav_positions` are
    additive keys not read by any pre-2026-11-30 consumer — but at least
    two KNOWN consumers of the OLDER cash/pos_m2m-sums-to-nav assumption
    (`PerformancePage.svelte`'s NAV grid, `pulseColumns.js:
    mkNavBreakdownCols()`) have NOT yet been updated to read the new
    fields as of this writing — see the dated CLAUDE.md entry.

    Each broker-account call is wrapped in its own try/except so a
    single offline broker doesn't break the whole snapshot. The
    `errors` list surfaces what was excluded; the `accounts` list
    is the inverse (what WAS included).

    `by_account` is the SSOT for every per-account NAV consumer
    (PerformancePage's NAV grid via `GET /api/nav/by-account`, and — by
    extension — the dashboard chip and NavCard, which all read the same
    `compute_firm_nav()` call). It is built by `_accumulate_by_account()`
    re-running the SAME per-account-filtered `_funds_from_df` /
    `_positions_unrealised_only_from_df` / `_positions_from_df` (v4) /
    `_holdings_from_df` / `_funds_kite_cash_from_df` /
    `_positions_kite_mtm_from_df` calls the firm-level aggregates use,
    plus `_fetch_realized_pnl_phase()`'s own per-account resolution, so
    `sum(row.nav for row in by_account.values()) == nav` holds by
    construction (module-level invariant test:
    `backend/tests/test_nav_by_account.py`).

    Vectorized via Polars — each per-account DataFrame is converted
    once with pl.from_pandas() and aggregated with .sum() expressions
    instead of .iterrows() (~50-100× faster on typical 5-account frames).
    """
    from backend.brokers.kite_ticker import get_ticker as _get_ticker
    from backend.shared.helpers.date_time_utils import timestamp_indian

    today = timestamp_indian().date()

    _ticker = _get_ticker()
    accounts_in: list[str] = []
    errors: list[str] = []
    cash_by_acct: dict[str, float] = {}
    unrealised_by_acct: dict[str, float] = {}
    today_realised_by_acct: dict[str, float] = {}
    hold_by_acct: dict[str, float] = {}
    # v4 fallback leg (2026-11-30, operator-approved) — the OLD combined
    # positions_mtm (`unrealised[qty!=0] + realised`, ungated), per
    # account. Used ONLY for a non-Kite account (today: Dhan/Groww) —
    # see `_nav_account_row()`'s own docstring.
    positions_mtm_v4_by_acct: dict[str, float] = {}
    # Kite real-cash NAV fix (2026-12-03) — see nav.py module
    # docstring's "Kite real-cash NAV fix" section. Populated ONLY for
    # the two legs that need Kite-specific treatment; every other
    # account's dict entry stays absent (defaults to 0.0 below), which
    # is harmless since a non-Kite account's `nav` never reads these.
    kite_cash_by_acct: dict[str, float] = {}
    kite_positions_mtm_by_acct: dict[str, float] = {}

    # 2026-09-27 council audit: previously called for its registry-
    # populating side-effect only and the result discarded — now also
    # passed to _fetch_funds_phase as the "every configured account
    # should have produced a margins row" expected set (see
    # _recover_missing_margins_accounts's docstring for why margins
    # specifically needs this boundary-agnostic expected-vs-actual
    # check rather than relying on attrs alone).
    expected_accounts = await _resolve_conn_keys()
    # F9, second half — see `_resolve_inactive_db_accounts()`'s own
    # docstring. Resolved once, up front, alongside `expected_accounts`
    # (both are cheap DB reads, not broker round-trips) so it's
    # available below regardless of which phase(s) actually ran.
    _inactive_db_accounts = await _resolve_inactive_db_accounts()
    # Fire all three broker phases concurrently instead of sequentially —
    # each phase does its own broker round-trip (funds/positions/holdings),
    # and running them one-after-another made compute_firm_nav() pay the
    # SUM of three round-trips on a cold cache, while the frontend's own
    # separate funds/positions/holdings requests fetch in parallel and
    # only pay one each. Operator: "loading firm nav takes more time in
    # performance page. the other grid elements are loaded fast."
    # Safe to parallelize: each phase mutates its own by-account dict
    # (cash_by_acct/unrealised_by_acct/hold_by_acct); accounts_in/errors
    # are shared lists appended to by all three, but asyncio's
    # single-threaded cooperative scheduling makes list.append/
    # _merge_accounts's membership-check-then-append atomic between
    # await points — no true preemption occurs mid-statement.
    #
    # `cash_total` (v5: cash_sod + option_premium) is STILL fetched here —
    # it is no longer summed into `nav`, but it remains the
    # informational, independently-tested signal of broker cash health
    # (`_funds_null_cash_accounts` et al. — see module docstring for why
    # this was chosen over repurposing the field).
    cash_total, unrealised_live, holdings_mtm = await asyncio.gather(
        _fetch_funds_phase(
            accounts_in, errors, cash_by_acct, expected_accounts,
            kite_cash_by_acct,
        ),
        _fetch_positions_phase(
            accounts_in, errors, unrealised_by_acct, today_realised_by_acct,
            positions_mtm_v4_by_acct, kite_positions_mtm_by_acct,
        ),
        _fetch_holdings_phase(accounts_in, errors, _ticker, hold_by_acct),
    )

    # 2026-11-20 fix (F9, final safety net — live incident: ZG0790 was
    # `is_active=False` for most of a day, and NAV silently omitted it
    # entirely with no understated flag at all).
    #
    # `expected_accounts` now includes every DB-known `broker_accounts`
    # row, active or not (see `_resolve_conn_keys()`'s own docstring).
    # The margins/funds phase already reacts to that expansion via
    # `_recover_missing_margins_accounts()` — margins is the ONE leg
    # where "expected but absent" is unambiguous (every account always
    # produces exactly one row on a healthy fetch; see that function's
    # own docstring), so a disabled account with a real funds LKG lands
    # as an informational "degraded — served last-known-good" entry,
    # correctly NOT understated, and is merged into `accounts_in`.
    #
    # This check is the layer ABOVE that: a DB-known account that
    # contributed NOTHING AT ALL — not even a margins LKG substitute
    # (a cold account, or one that was never fetched before being
    # disabled) — would otherwise vanish from `accounts_in` entirely,
    # exactly reproducing the live incident with zero signal. Checking
    # `accounts_in` (not `pos_by_acct`/`hold_by_acct` individually) is
    # deliberate: positions and holdings CAN legitimately be flat/empty
    # for a healthy, active account (same reasoning
    # `_recover_missing_margins_accounts`'s own docstring gives for why
    # ITS check is scoped to margins only), so a per-leg "not in
    # pos_by_acct" test would false-positive on every genuinely flat
    # account. `accounts_in` has no such ambiguity: an account is added
    # to it only when SOME phase actually produced a row for it
    # (healthy fetch OR a real LKG substitute) — an account absent from
    # it contributed literally nothing.
    #
    # This check alone is NOT sufficient once margins has a real LKG for
    # a disabled account (the realistic post-F4 steady state): margins'
    # own recovery merges that account into `accounts_in`, so it no
    # longer reads as "truly absent" here even though its positions/
    # holdings legs are still silently zero. See the dedicated,
    # `is_active`-keyed check immediately below, which closes that case
    # directly instead of relying on `accounts_in` membership.
    if expected_accounts:
        _truly_absent = sorted(set(expected_accounts) - set(accounts_in) - {"TOTAL"})
        _already_flagged = {
            e for e in errors if e.startswith(_UNDERSTATED_TAG)
        }
        for _acct in _truly_absent:
            # Skip when the margins-specific path already produced an
            # UNDERSTATED entry naming this exact account (e.g. margins
            # itself had no LKG either) — both checks would otherwise
            # report the identical fact twice in `note`. A dedicated
            # per-phase entry (margins, positions, etc. naming this
            # account) always wins; this generic entry is the fallback
            # for when NOTHING else already said so.
            if any(_acct in e for e in _already_flagged):
                continue
            errors.append(
                f"{_UNDERSTATED_TAG}account: {_acct} contributed no data "
                f"(cash/positions/holdings) to this NAV computation"
            )

    # F9, second half (advisor-driven correction) — a disabled account's
    # positions/holdings are UNKNOWN, not a confirmed zero, regardless
    # of whether margins happened to find a real LKG for it (which would
    # otherwise mask the gap above by merging the account into
    # `accounts_in`). Keyed directly on the DB's own `is_active` column
    # via `_resolve_inactive_db_accounts()` — see that function's own
    # docstring for why a registry-diff-based check would false-positive
    # during a transient UDS blip, and why margins/positions/holdings
    # genuinely need separate treatment here (margins has an unambiguous
    # per-account presence signal; positions/holdings do not). Fires
    # EVERY cycle an account stays disabled — operator-visible
    # consequence: `write_nav_snapshot()` skips for up to the retry-grace
    # window, then force-writes labeled UNDERSTATED, for as long as that
    # account remains inactive. This is the plan's own explicit ask
    # ("mark the NAV write understated=True when any known account —
    # active or not — has no data contributing to the total"), not an
    # accidental side effect.
    for _acct in sorted(a for a in _inactive_db_accounts if a and a != "TOTAL"):
        errors.append(
            f"{_UNDERSTATED_TAG}account: {_acct} disabled — "
            f"positions/holdings not fetched"
        )

    # v5: cumulative_realized_pnl — runs AFTER the three broker phases
    # (not folded into the asyncio.gather() above), because it depends on
    # `today_realised_by_acct`, which `_fetch_positions_phase` only
    # finishes populating once that gather() completes. This is a local
    # DB query, not a broker round-trip, so the small sequential addition
    # here does not reintroduce the sum-of-three-round-trips perf
    # regression `asyncio.gather()` above exists to avoid (see
    # `TestComputeFirmNavPhasesRunConcurrently` in test_nav_by_account.py).
    realized_by_acct: dict[str, float] = {}
    covered_by_acct: dict[str, bool] = {}
    cumulative_realized_pnl = await _fetch_realized_pnl_phase(
        accounts_in, errors, today_realised_by_acct, realized_by_acct, today=today,
        expected_accounts=expected_accounts, covered_by_account=covered_by_acct,
    )

    # v5: cash_flows_net — always 0.0 today; see _resolve_net_cash_flows's
    # own docstring for the forward-wiring contract. Resolved per account
    # (not a single flat call) so a future real implementation can key on
    # account + as_of_date without a signature change at any call site.
    cash_flows_by_acct: dict[str, float] = {}
    cash_flows_net = 0.0
    for acct in accounts_in:
        if not acct or acct == "TOTAL":
            continue
        cf = await _resolve_net_cash_flows(acct, today)
        cash_flows_by_acct[acct] = cf
        cash_flows_net += cf

    # Per-account `by_account` rows, EACH using its own correctly-chosen
    # formula — Kite real-cash (2026-12-03 fix) vs. the unchanged v4
    # fallback for every other broker — see `_nav_account_row()`'s own
    # docstring. The firm-wide `nav` is the SUM of these rows' own
    # `nav` values — never a separate firm-level formula — so
    # `sum(by_account) == nav` holds by construction across both
    # branches at once.
    by_account: dict[str, dict[str, float]] = {}
    for acct in accounts_in:
        c = cash_by_acct.get(acct, 0.0)
        u = unrealised_by_acct.get(acct, 0.0)
        h = hold_by_acct.get(acct, 0.0)
        r = realized_by_acct.get(acct, 0.0)
        cf = cash_flows_by_acct.get(acct, 0.0)
        v4_pos = positions_mtm_v4_by_acct.get(acct, 0.0)
        covered = covered_by_acct.get(acct, False)
        broker_kind = _resolve_broker_kind_for_account(acct)
        kite_cash = kite_cash_by_acct.get(acct, 0.0)
        kite_pos = kite_positions_mtm_by_acct.get(acct, 0.0)
        by_account[acct] = _nav_account_row(
            acct, c, u, h, r, cf, v4_pos, covered,
            broker_kind, kite_cash, kite_pos,
        )

    nav = sum(row["nav"] for row in by_account.values())

    # `understated` (2026-09-27 council audit follow-up) — the subset of
    # `errors` where a leg genuinely contributed LESS than its real value
    # this cycle (no LKG anywhere to freeze to). `errors` as a whole stays
    # the broader "something was degraded" signal (drives `note` + the
    # public route's masking + auth.py's `stale`); `understated` is the
    # narrower "the NUMBER is actually wrong" signal `write_nav_snapshot`
    # gates its never-poison-a-clean-row check on. An LKG-substituted
    # account (real, if slightly old, values) is intentionally NOT in
    # this list — see `_UNDERSTATED_TAG`'s docstring.
    #
    # 2026-11-30 (operator-approved correction — this is NOT the behaviour
    # of an earlier version of this redesign): an account with NO
    # `broker_pnl_history` coverage at all (today: every Dhan/Groww
    # account) is no longer flagged `_UNDERSTATED_TAG` for that reason —
    # that account's `nav` instead uses the OLD v4 formula in full (cash
    # included), which is a deliberate, equally-valid, currently-
    # permanent per-account formula choice, not a degraded state. A
    # GENUINE realized-P&L gap (a mask collision, the coverage query
    # itself failing this cycle, or a stale-but-covered account missing
    # real trading sessions between its last sync and today) is still
    # flagged — see `_fetch_realized_pnl_phase()`'s own docstring for the
    # exact distinctions.
    understated = [e for e in errors if e.startswith(_UNDERSTATED_TAG)]

    return {
        "nav": round(nav, 2),
        "cash_total": round(cash_total, 2),                      # informational aggregate — see module docstring
        "positions_mtm": round(unrealised_live, 2),               # informational aggregate: unrealised_live only
        "holdings_mtm": round(holdings_mtm, 2),                   # = Σ holding.cur_val
        "cumulative_realized_pnl": round(cumulative_realized_pnl, 2),  # informational aggregate
        "cash_flows_net": round(cash_flows_net, 2),                     # informational aggregate (always 0.0 today)
        "accounts": sorted(accounts_in),
        "errors": errors,
        "understated": understated,
        "by_account": by_account,
    }


async def write_nav_snapshot(
    target_date: Optional[date] = None, force: bool = False,
) -> dict:
    """Compute today's NAV and write it to `nav_daily` (upsert).
    Returns the snapshot dict + the row id.

    Idempotent — same `as_of_date` re-writes the existing row (e.g.
    operator triggers a recompute mid-day after an outage clears).

    Never-poison-persisted-storage guard (mirrors CLAUDE.md's "Staleness
    indicator freeze rule" — the positions/holdings frontend cache
    invariant "any response carrying stale_accounts... is never written
    to Tier 2 [localStorage]... to prevent poisoning the cache with a
    masked-failure value", applied here to `nav_daily`, the persisted
    analog).

    Gates purely on `snap["understated"]` (NOT the broader `errors`):
    an LKG-substituted account's contributed number is correct (if
    slightly old) — that degradation is informational only (still
    recorded in `note`) and must NOT block the write. An understated
    leg (no LKG anywhere — the number is actually wrong, not just old)
    skips the write UNLESS `force=True`, even for the day's first-ever
    snapshot — 2026-09-27 council audit follow-up: the scheduled 23:45
    IST write is usually the day's ONLY write, so a narrower "only skip
    if it would overwrite an already-clean row" guard never engages for
    that case, letting a permanently-understated row land as
    investor-facing history with only an easy-to-miss `note` marking it.
    A MISSING `nav_daily` row for a day is operator-visible (a gap in
    the NAV history chart/table); an understated one silently looks
    like a real, if bad, day.

    `force=True` (2026-09-27 council audit, second-pass refinement):
    the retry window for a skipped write is short and finite —
    `_run_nav_compute_once` (background.py) only retries between the
    scheduled fire time (~23:45 IST) and IST midnight (`now.time() <
    target`'s gate stops firing once `today` rolls over), and there is
    no backfill path (`POST /compute` always targets TODAY's live
    broker state, never a past date). A single account stuck offline
    all evening (documented Dhan margins flakiness — see
    `_MARGINS_SSOT_TTL`'s comment) would otherwise mean this trading
    day NEVER gets a `nav_daily` row at all — permanently, not just
    delayed — which breaks unit pricing (units × nav_per_unit) and the
    8-year SEBI audit history worse than a visibly-marked understated
    row would. `_run_nav_compute_once` passes `force=True` once the
    clock passes `target + _NAV_FORCE_GRACE` (NOT a fixed IST-midnight-
    adjacent time — see that constant's own docstring for why it must
    be relative to `target`) so a degraded-but-present row always beats
    a permanent gap, while every earlier attempt still gets the full
    skip-and-retry protection.

    OPERATOR POLICY DECISION (2026-09-27, confirmed): a forced write
    (`force=True` with `understated` legs) NEVER downgrades an
    already-good row. Before writing, this function checks whether a
    `nav_daily` row already exists for `target` — if one does (e.g. an
    earlier cycle that day computed cleanly, or an interim NSE-close
    snapshot), the forced write is skipped entirely and that existing
    row is left untouched, rather than being overwritten by a later,
    worse (understated) number from an account that broke afterward.
    Forcing only ever fills a genuine GAP (no row for `target` yet), it
    never regresses one. An account that stays broken with no
    last-known-good available (e.g. an expired credential), on a day
    with no earlier clean row, still gets a FORCED, clearly-labelled
    (`note` contains "UNDERSTATED" / "FORCED") understated row rather
    than the day having none at all — that residual case is accepted
    as strictly better than a permanent gap. `_NAV_FORCE_GRACE`
    (background.py) is a module constant the operator may want tuned
    (or exposed via `/admin/settings`) depending on how much protection
    window vs. guaranteed-daily-row they prefer.

    Returns `snap` with `snap["skipped_write"] = True` added when the
    write was skipped (only possible when NOT forced) —
    `_run_nav_compute_once` checks this to pop its once-per-day latch
    so the next 30s poll retries instead of considering the day done.
    """
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from backend.api.database import async_session
    from backend.api.models import NavDaily
    from backend.shared.helpers.date_time_utils import timestamp_indian

    snap = await compute_firm_nav()
    target = target_date or timestamp_indian().date()

    note = None
    if snap["errors"]:
        note = "errors: " + " | ".join(snap["errors"])[:500]

    if snap.get("understated") and not force:
        logger.warning(
            f"nav_daily: SKIPPED write for {target.isoformat()} — understated "
            f"legs (no last-known-good available): "
            f"{' | '.join(snap['understated'])[:400]}"
        )
        return {**snap, "skipped_write": True}

    if snap.get("understated") and force:
        from sqlalchemy import select

        async with async_session() as _chk:
            _existing_id = await _chk.scalar(
                select(NavDaily.id).where(NavDaily.as_of_date == target)
            )
        if _existing_id is not None:
            # A row for today already exists (an earlier clean cycle, or an
            # interim snapshot) — never downgrade it with a later, worse
            # understated number. Forcing only ever fills a genuine gap.
            logger.warning(
                f"nav_daily: SKIPPED forced write for {target.isoformat()} — "
                f"a row already exists for today; never downgrade an "
                f"existing good/interim snapshot with an understated one: "
                f"{' | '.join(snap['understated'])[:400]}"
            )
            return {**snap, "skipped_write": True}
        logger.warning(
            f"nav_daily: FORCED write for {target.isoformat()} after the "
            f"retry grace period despite understated legs — no row exists "
            f"for today yet, so a degraded row beats a permanent gap: "
            f"{' | '.join(snap['understated'])[:400]}"
        )
        note = (note or "") + " [FORCED after retry grace — value UNDERSTATED]"

    async with async_session() as s:
        stmt = pg_insert(NavDaily).values(
            as_of_date=target,
            nav=snap["nav"],
            cash_total=snap["cash_total"],
            positions_mtm=snap["positions_mtm"],
            holdings_mtm=snap["holdings_mtm"],
            accounts_snapshot=snap["accounts"],
            note=note,
        ).on_conflict_do_update(
            index_elements=["as_of_date"],
            set_=dict(
                nav=snap["nav"],
                cash_total=snap["cash_total"],
                positions_mtm=snap["positions_mtm"],
                holdings_mtm=snap["holdings_mtm"],
                accounts_snapshot=snap["accounts"],
                note=note,
            ),
        )
        await s.execute(stmt)
        await s.commit()
    # 2026-12-13 fix — the log line's cash/pos terms are now the SAME
    # `nav_cash`/`nav_positions` legs `nav` is actually built from per
    # account (see `_nav_account_row()`'s own docstring), summed across
    # `by_account`, so `cash + pos + hold` in this line always equals
    # `nav` exactly — for EVERY account, Kite or not. Before this fix,
    # the line used the firm-wide INFORMATIONAL aggregates
    # (`snap["cash_total"]`/`snap["positions_mtm"]`), which no longer
    # reconcile to `nav` for a Kite-formula account (confirmed gap
    # ≈₹47.8L on a real `nav_daily` row — see docs/reference/nav-pnl.md's "Fix 4"
    # write-up). The PERSISTED `cash_total`/`positions_mtm` columns
    # above are intentionally UNCHANGED — adding real persisted
    # `nav_cash`/`nav_positions` columns is a separate, bigger decision
    # (a migration) left to the operator, not done here.
    _log_cash_total = sum(
        row.get("nav_cash", 0.0) for row in (snap.get("by_account") or {}).values()
    )
    _log_pos_total = sum(
        row.get("nav_positions", 0.0) for row in (snap.get("by_account") or {}).values()
    )
    logger.info(
        f"nav_daily: wrote NAV ₹{snap['nav']:,.0f} for {target.isoformat()} "
        f"(cash ₹{_log_cash_total:,.0f} + pos ₹{_log_pos_total:,.0f} "
        f"+ hold ₹{snap['holdings_mtm']:,.0f}, accts={len(snap['accounts'])}, "
        f"errors={len(snap['errors'])})"
    )
    return snap
