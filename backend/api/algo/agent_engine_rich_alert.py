"""Rich-alert row building, grouping and expiry/exit enrichment helpers.

Extracted verbatim from agent_engine.py (no behaviour change); the facade
re-exports every name.
"""

import asyncio
import html

from backend.api.algo.agent_engine_latch import _v2_real_matches
from backend.api.algo.agent_evaluator import windowed_rate
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.agent_engine")  # same logger object as the facade


def _v2_format_threshold(kind: str, threshold) -> str:
    """Format a threshold value with units appropriate to the alert kind.

    kind must be one of {static_pct, rate_pct, static_abs, rate_abs,
    negative_cash, negative_margin}. Non-numeric thresholds fall through to
    the str() fallback via the except branch.

    Belt-and-suspenders guard: some built-in agents (e.g. market-open-nse)
    hand-author an "always-true" sentinel threshold
    (-999999999) purely to drive a fire_at_time gate — never a real,
    displayable figure. Any threshold whose magnitude is absurdly large
    (>= 1e8, i.e. beyond any real ₹/% figure this app would ever alert on)
    is refused here and rendered as a neutral label instead, so a future
    agent definition that reuses this sentinel trick can't leak a
    fabricated number into the operator-facing alert even if its kind
    classification is ever wrong upstream.
    """
    try:
        thr = float(threshold)
        if abs(thr) >= 1e8:
            logger.warning(
                f"_v2_format_threshold: refusing to render sentinel-magnitude "
                f"threshold {thr!r} for kind={kind!r} — falling back to neutral label"
            )
            return "n/a"
        if kind in ('static_pct', 'rate_pct'):
            return f"{thr:.2f}%" + ("/min" if kind == 'rate_pct' else "")
        else:
            return f"-₹{abs(thr):,.0f}" + ("/min" if kind == 'rate_abs' else "")
    except Exception:
        return str(threshold)


def _ae_holdings_pct(row: dict) -> float | None:
    """Return day_change_percentage for a Holdings alert row, or None.

    Extracted from _v2_extract_pnl_fields to remove the ternary."""
    val = row.get('day_change_percentage')
    return float(val or 0) if val is not None else None


def _ae_funds_pnl(metric: str, value, row: dict) -> float:
    """Return the pnl float for a Funds section row.

    Fix #3/#4 — this now trusts the MATCH's already-resolved `value`
    (produced by the grammar's metric resolver — `cash` reads live
    'avail cash', `sod_cash` reads 'avail opening_balance', etc.) instead
    of independently re-reading raw columns with its own hard-coded
    field map. The old per-metric branch here read 'avail opening_balance'
    for `cash` even after the resolver itself was fixed to read live
    cash — so the alert BODY would keep showing SOD cash while the leaf
    actually fired on live cash. `row`/`metric` args are kept for call-
    site compatibility but are no longer consulted; extracted from
    `_v2_extract_pnl_fields` to keep that function's CC down."""
    return float(value) if value is not None else 0.0


# 2026-11-28 `loss-positions-total` redesign — these metrics compute a
# MODEL-DERIVED value that has no relationship to the row's own market
# `pnl`/`day_change_val` fields at all (they read `ctx.position_rows`/
# `ctx.spot_prices`/`ctx.alert_state`, not `row`). Without this set,
# `_v2_extract_pnl_fields`'s generic Positions fallback below would show
# the row's raw market `pnl` as the rendered "pnl" field right next to a
# theoretical/divergence threshold — a confirmed, misleading mismatch
# flagged before `loss-positions-total` shipped (the operator's whole
# point in redesigning that agent was to decouple it from market P&L).
# Trusting the match's own already-resolved `value` directly mirrors
# `_ae_funds_pnl`'s existing precedent (Fix #3/#4) of trusting a
# resolver's own value over independently re-reading raw columns.
#
# 2026-12 extension — the 3 `divergence_*`/`underlying_loss_divergence_
# total_signed` tokens from the `loss-positions-underlying-divergence`
# total-portfolio redesign are ADDED here for the identical reason: that
# metric is ALSO `market − theoretical` (a derived scalar, not `row[
# 'pnl']`), so a raw market "by und:"/"rate:" readout next to it would
# be equally misleading (see `_v2_enrich_position_alert`'s own docstring
# just below, which suppresses both enrichments for every token in this
# set). The frozenset name is kept as-is (not renamed) to avoid touching
# every one of this set's existing comment/reference sites for a
# cosmetic rename; "theoretical" is read loosely here as "model-derived,
# not a raw row read."
_THEORETICAL_LOSS_METRICS = frozenset({
    'theoretical_total_loss', 'theoretical_daily_loss',
    'theo_total_rate_abs', 'theo_total_rate_pct',
    'underlying_loss_divergence_total_signed',
    'divergence_total_rate_abs', 'divergence_total_rate_pct',
})


def _v2_extract_pnl_fields(row: dict, section: str, metric: str,
                           value) -> tuple[float, float | None]:
    """Return (pnl, pct) appropriate for the given section.

    - Holdings  → day_change_val + day_change_percentage
    - Positions → pnl; pct stays None (computed later when used_margin is known)
      — EXCEPT the theoretical-loss metrics (`_THEORETICAL_LOSS_METRICS`),
      which trust the match's own already-resolved `value` instead.
    - Funds     → metric-driven field; pct always None
    """
    if section == 'Holdings':
        pnl: float = float(row.get('day_change_val', 0) or 0)
        pct: float | None = _ae_holdings_pct(row)
    elif section == 'Positions':
        if metric == 'day_val':
            pnl = float(row.get('day_change_val', 0) or 0)
        elif metric in _THEORETICAL_LOSS_METRICS:
            pnl = float(value) if value is not None else 0.0
        else:
            pnl = float(row.get('pnl', 0) or 0)
        pct = None  # computed later only when we have used_margin
    else:  # Funds
        pnl = _ae_funds_pnl(metric, value, row)
        pct = None
    return pnl, pct


def _v2_underlying_breakdown(df_positions, scope_label: str) -> list[dict]:
    """Compute per-underlying P&L breakdown for a position alert row.

    Returns empty list when the breakdown feature flag is off, when imports
    fail, or when df_positions is None (caller guards that before calling).
    """
    from backend.shared.helpers.settings import get_bool, get_int
    from backend.shared.helpers.summarise import breakdown_positions_by_underlying
    if not get_bool('alerts.show_underlying_breakdown', True):
        return []
    top_n = get_int('alerts.max_underlyings_per_alert', 5)
    return breakdown_positions_by_underlying(df_positions, account=scope_label, top_n=top_n)


def _v2_static_rate_enrichment(alert_state: dict, kind: str, scope_label: str,
                               rate_window_min: int) -> float | None:
    """Compute ΔP&L/min from pnl_history for static position alerts.

    Fix #1 — routed through the SAME `windowed_rate` helper the live
    `pnl_rate_abs`/`pnl_rate_pct` metrics use, so a static alert's
    displayed rate no longer shows a raw one-poll Δ ("-28k/min") when the
    live metric itself would have returned None for insufficient sample
    count/span. Anchored on the last sample's own timestamp (not
    wall-clock `now`) since this runs once, right after dispatch, using
    whatever history existed at that moment.
    """
    from backend.shared.helpers.settings import get_bool
    if not get_bool('alerts.show_rate_in_static_alerts', True):
        return None
    hist = (alert_state.get('pnl_history') or {}).get(('positions', scope_label), []) or []
    if not hist:
        return None
    # field_idx=1 → pnl ₹/min, matching rate_abs metric
    return windowed_rate(hist, hist[-1][0], rate_window_min, field_idx=1)


def _v2_expiry_detail_for_row(scope_tok: str, row: dict) -> "str | None":
    """For an `positions.expiring_today`-family match (the base scope and
    its `.mcx_unhedged`/`.nfo` siblings), return a short, explicit
    "{symbol} — {exchange}, expires {date} ({weekday})" string so the
    rendered alert clearly names which contract and exchange is at risk
    instead of only an account code and a bare pnl figure.

    Operator complaint (2026-11-26): "the expiry risk should clearly
    say the expiry day and exchange" — the generic kind/threshold table
    `_v2_match_to_alertrow` otherwise builds carries neither; `row`
    already has `tradingsymbol`/`exchange`, it just was never surfaced.

    Returns None for any other scope (so this never touches an
    unrelated alert's rendering) or when the symbol doesn't parse.
    """
    if not (scope_tok or '').startswith('positions.expiring_today'):
        return None
    sym = row.get('tradingsymbol') or ''
    if not sym:
        return None
    exchange = (row.get('exchange') or '').upper() or 'unknown exchange'
    from backend.api.algo.grammar import _parsed_or_none
    parsed = _parsed_or_none(sym)
    expiry = parsed.get('expiry') if parsed else None
    if expiry:
        return f"{sym} — {exchange}, expires {expiry:%d-%b-%Y} ({expiry:%a})"
    return f"{sym} — {exchange}"


def _v2_derive_section(scope_tok: str) -> str:
    """Map a scope token prefix to its alert section label."""
    if scope_tok.startswith('holdings'):
        return 'Holdings'
    if scope_tok.startswith('positions'):
        return 'Positions'
    return 'Funds'


# Calendar/state tokens that drive the pre-close and expiry-day awareness
# agents (market-preclose-mcx-v2/market-preclose-nonmcx/expiry-day-mcx-v2/
# expiry-day-nse-v2) carry no real P&L — they are facts about the clock or
# the calendar, not a breach. Before this map existed, a match on one of
# these fell straight into the generic per-account kind/threshold table:
# scope rendered as the meaningless 'TOTAL' (these conditions are
# funds.total-scoped with no account/underlying in `row`), and the "value"
# rendered as a raw number (e.g. "1.00 (== 1.0)" for a boolean token, or
# "28 (<= 30)" for a minutes-remaining token) — operator-reported as
# "showing total values" with no indication the alert was about a pre-close
# or expiry reminder at all. `_v2_reminder_only_line()` below recognizes an
# all-reminder-metric match set and returns a clear, human line instead.
_V2_REMINDER_METRIC_LABELS = {
    "minutes_until_mcx_close": "MCX closes in 30 minutes",
    "minutes_until_nse_close": "NSE closes in 30 minutes",
    "is_mcx_expiry_today":     "a held MCX position expires today",
    "is_nse_expiry_today":     "a held NSE/NFO position expires today",
    # Flat, single-leaf tokens (2026-10-29 consolidation) — each already
    # encodes "expiring today AND within N minutes of close" for BOTH
    # exchanges internally (see grammar_tokens/metric_is_expiry_preclose_
    # {alert,close}_window.py), so one label covers the whole firing; no
    # compound match set to join like the two entries above still support
    # for any pre-existing row shape.
    "is_expiry_preclose_alert_window": "a held MCX or NFO position expires today, within 65 minutes of that exchange's close",
    "is_expiry_preclose_close_window": "a held MCX or NFO position expires today, within 60 minutes of that exchange's close",
    # Per-exchange split (2026-11-26) — the combined labels above stay
    # registered (no live BUILTIN_AGENTS consumer, but not verified dead
    # for every custom agent — see metric_is_expiry_preclose_alert_
    # window.py's own docstring). Each new label names ITS OWN exchange
    # only — the whole point of the split was to stop a rendered line
    # naming an exchange that isn't the one that actually fired.
    "is_mcx_expiry_preclose_alert_window": "a held MCX position expires today, within 65 minutes of MCX's close",
    "is_nse_expiry_preclose_alert_window": "a held NSE/NFO position expires today, within 65 minutes of NSE's close",
    "is_mcx_expiry_preclose_close_window": "a held MCX position expires today, within 60 minutes of MCX's close",
    "is_nse_expiry_preclose_close_window": "a held NSE/NFO position expires today, within 60 minutes of NSE's close",
    # Deliberately NOT in `_V2_EXPIRY_DAY_METRICS` below — that set drives
    # the "Expiry pre-close" PREFIX, which would be misleading on a
    # morning snapshot (implies close is imminent). Omitting both means
    # `_v2_reminder_only_line` falls back to each agent's own `name`
    # ("MCX morning preview" / "NSE morning preview") as the prefix
    # instead. Two separate keys, not one shared label — these are two
    # separate per-exchange agents/tokens (see
    # `metric_is_expiry_morning_preview_window.py`'s own module
    # docstring for why a shared metric is unsafe here).
    "is_mcx_expiry_morning_preview_window": "a held MCX position expires today",
    "is_nse_expiry_morning_preview_window": "a held NSE/NFO position expires today",
    # #127: must be listed, or the single agent's fire takes the generic breach path
    # (an alert on every tick) instead of the reminder path that suppresses it.
    "is_expiry_close_active": "a held MCX or NFO position expires today",
}

# Metrics whose firing means "today is an expiry day" — drives the
# "Expiry pre-close" prefix below. Kept as its own set (not a suffix/
# prefix string check) now that the consolidated tokens don't share the
# old `_expiry_today` naming pattern.
_V2_EXPIRY_DAY_METRICS = {
    "is_mcx_expiry_today", "is_nse_expiry_today",
    "is_expiry_preclose_alert_window", "is_expiry_preclose_close_window",
    "is_mcx_expiry_preclose_alert_window", "is_nse_expiry_preclose_alert_window",
    "is_mcx_expiry_preclose_close_window", "is_nse_expiry_preclose_close_window",
    "is_expiry_close_active",
}


def _v2_reminder_only_line(agent, matches: list[dict]) -> str | None:
    """Return a clear one-line label when every match is a calendar/state
    reminder metric (see `_V2_REMINDER_METRIC_LABELS`), or None when any
    match is a real P&L breach — the generic kind/threshold table still
    renders for everything else, unchanged.

    A compound `{"all": [...]}` condition (e.g. the retired expiry-day-mcx-v2,
    which ANDed `is_mcx_expiry_today` with `minutes_until_mcx_close`) used to
    produce one match per unkeyed leaf (see `_eval_all`'s docstring —
    TOTAL-scoped leaves have no join key, so both survive independently), so
    `metrics` below can still legitimately hold more than one entry for an
    older condition shape — the current built-in agents are single flat
    leaves and always produce exactly one.

    An `is_*` flag that matched while false (`== 0`, e.g. market-preclose-
    nonmcx) adds no note and no prefix: the labels describe a true flag (#218).
    """
    matches = _v2_real_matches(matches)
    metrics = {m['metric'] for m in matches}
    if not metrics or not metrics.issubset(_V2_REMINDER_METRIC_LABELS):
        return None
    asserted = sorted({
        m['metric'] for m in matches
        if not (m['metric'].startswith('is_') and m.get('value') == 0)
    })
    if not asserted:
        return agent.name
    notes = [_V2_REMINDER_METRIC_LABELS[m] for m in asserted]
    is_expiry = any(m in _V2_EXPIRY_DAY_METRICS for m in asserted)
    prefix = "Expiry pre-close" if is_expiry else agent.name
    return f"{prefix} — {' — '.join(notes)}"


def _v2_expiry_account_lines(exch_positions: list) -> list[str]:
    """Group one exchange's expiring positions by ACCOUNT and render a
    compact "Account: ... / Close: SYM1, SYM2" block per account that
    has at least one leg genuinely needing closure.

    2026-11-27 (operator: "the exp alerts can show the only the options
    that need to be closed. you can show account, the symbol list to be
    closed. update exp alert messages to keep it simple and easy to
    understand") — replaces the old per-ROOT breakdown that showed
    side/qty-in-lots and the engine's own `close_reason` narrative
    (e.g. "MCX unhedged ITM after 4-rule netting (residual qty +1;
    theta=-1.200)") with ONLY the account + a plain symbol list. The
    engine's `close_reason`/`theta`/`residual_qty` fields are untouched
    — this function simply stops rendering them in the alert text; they
    remain available on the position object for anything else that
    reads it (e.g. the Positions grid / Exp-close tab).

    A leg with `moneyness == "UNKNOWN"` (underlying LTP lookup failed,
    so the engine could not determine ITM/OTM and therefore also could
    not set `needs_close`) is NEVER silently dropped — that would be a
    false "all clear" on exactly the kind of failure the removed
    `_v2_expiry_root_unknown_lines` existed to surface loudly. It is
    rendered under a separate "Check (price unavailable):" line in the
    SAME account block, kept distinct from "Close:" so a symbol that
    genuinely needs closing is never confused with one that merely
    couldn't be evaluated.

    `mask_account` is called exactly once per account (not idempotent —
    see its own docstring). Symbols are de-duplicated and sorted within
    each account (the same tradingsymbol can appear more than once,
    e.g. under different products), and accounts are sorted so the
    output is deterministic."""
    from backend.shared.helpers.utils import mask_account

    by_acct: dict[str, dict[str, set]] = {}
    for p in exch_positions:
        if p.needs_close:
            bucket_key = "close"
        elif p.moneyness == "UNKNOWN":
            bucket_key = "unknown"
        else:
            continue
        acct = mask_account(p.account or "")
        bucket = by_acct.setdefault(acct, {"close": set(), "unknown": set()})
        # #117: a leg closed only because of the ITM buffer says so.
        tag = " (ITM+buffer)" if bucket_key == "close" and p.moneyness == "ITM+buffer" else ""
        bucket[bucket_key].add(p.tradingsymbol + tag)

    lines: list[str] = []
    for acct in sorted(by_acct):
        bucket = by_acct[acct]
        lines.append(f"Account: {acct}")
        if bucket["close"]:
            lines.append(f"  Close: {', '.join(sorted(bucket['close']))}")
        if bucket["unknown"]:
            lines.append(f"  Check (price unavailable): {', '.join(sorted(bucket['unknown']))}")
    return lines


async def _v2_expiry_exchange_section(exch: str, label: str, all_expiring: list) -> str | None:
    """Render one exchange's account-grouped breakdown section — ONLY
    the accounts holding a symbol that genuinely needs attention (a
    needs_close leg, or an UNKNOWN-moneyness leg), or None when this
    exchange has nothing that needs attention (no expiring positions at
    all, OR every expiring leg is already netted/OTM with nothing to
    close and nothing unconfirmed).

    2026-11-27 (operator: "show account, the symbol list to be closed...
    keep it simple") — this used to group by ROOT and render one line
    per leg with side/qty/the engine's internal close_reason narrative.
    It now groups by ACCOUNT and renders only the plain symbol list via
    `_v2_expiry_account_lines()`. A leg that needs no action (MCX: fully
    netted within its root; NFO: OTM) is still never mentioned at all —
    that "omit, don't demote" rule (2026-11-26) is unchanged, only the
    presentation of what IS shown is simplified further. Every caller
    of this function's own caller (`_v2_expiry_scan_and_render()`)
    renders an explicit "nothing to close" fallback when this function
    returns `None`, so a position needing no action is never silently
    blank — see `_v2_expiry_no_action_fallback()`."""
    exch_positions = [p for p in all_expiring if (p.exchange or "").upper() == exch]
    if not exch_positions:
        return None

    lines = _v2_expiry_account_lines(exch_positions)
    if not lines:
        return None
    return f"{label}:\n" + "\n".join(lines)


def _v2_expiry_context_shim(context: dict | None):
    """Thin delegator to the shared `expiry_context_shim()`
    (2026-11-24, audit finding #18) — kept as its own name/module
    location purely so existing callers/imports/tests in this module
    are unaffected. Previously a byte-identical duplicate of
    `actions_live.py:_al_expiry_context_shim`, deliberately copy-pasted
    instead of imported to avoid a circular import between this module
    and `actions_live.py`. The real body now lives in
    `expiry_context_shim.py`, which neither module needs to import the
    other to reach — see that module's own docstring for the 2026-11-23
    `.now`-omission incident this duplication once let slip through."""
    from backend.api.algo.expiry_context_shim import expiry_context_shim
    return expiry_context_shim(context)


async def _v2_expiry_scan_and_render(exchange: str, *, check_frames: bool = True) -> tuple[str | None, list]:
    """Shared core: run `ExpiryEngine.scan_positions()`, then render ONE
    exchange's breakdown AND return that exchange's own raw expiring
    positions — regardless of `needs_close` — so a caller (the morning-
    preview sibling) can name every held underlying expiring today,
    not only the ones that genuinely need closing.

    Returns `(breakdown, exch_positions)`:
      - `breakdown` is the rendered Close:/Check: text when at least
        one leg genuinely needs closing (or is UNKNOWN-moneyness and
        must be surfaced, never silently dropped); `None` when nothing
        needs closing — no expiring positions at all, OR every
        expiring leg is already netted/OTM with nothing to close and
        nothing unconfirmed; or the explicit "(position detail
        unavailable ...)" string on a scan FAILURE — a transient error
        must never be treated the same as "nothing to report" (fail
        loud, matching this module's own convention elsewhere).
      - `exch_positions` is every raw position for THIS exchange the
        scan found expiring today, regardless of `needs_close` — `[]`
        on a scan failure or when nothing is expiring in this exchange
        at all.

    Two callers, two different policies for the `breakdown is None`
    case:
      - `_v2_expiry_morning_preview()` (morning-preview agents) turns
        `None` into an explicit "nothing to close" line via
        `_v2_expiry_no_action_fallback()` — that agent is the
        operator's once-a-day "today is an expiry day" mention and
        must say so even when nothing needs closing.
      - `_v2_expiry_preclose_alert_section()` (pre-close alert agents)
        passes `None` straight through, so the caller can skip sending
        an alert ENTIRELY (2026-11-30, operator: "if there are no
        positions on expiry no more alerts on the subject on the same
        day") — see that function's own docstring.

    2026-11-26 split: extracted from the old combined `_v2_expiry_
    position_breakdown()` (deleted — see `metric_is_expiry_preclose_
    alert_window.py`'s module docstring for the live incident: a single
    flat condition spanning both exchanges let an MCX-only fire render
    this exact fallback text while the alert's own title claimed
    something was expiring today, when the real cause was a day-early
    false trigger AND no exchange identity in the condition to begin
    with). Every caller now already knows its own single exchange from
    its own agent's condition — this function never re-derives a set.

    2026-11-26, same-day follow-up (operator: "only show the required
    info like the positions that only that need to be closed") — the
    per-root/per-leg "netted"/"no action (OTM)" demoted lines are gone
    (see `_v2_expiry_exchange_section`'s own docstring). That changed
    what `section is None` means: it is now ALSO true when expiring
    positions genuinely exist but none of them need closing (fully
    netted MCX roots / all-OTM NFO legs), not only when nothing expires
    at all."""
    from backend.api.algo.expiry import ExpiryEngine

    engine = ExpiryEngine()
    try:
        await asyncio.to_thread(engine.scan_positions)
    except Exception as e:
        logger.warning(f"_v2_expiry_scan_and_render: scan failed: {e}")
        return "(position detail unavailable this cycle — check the Positions grid or Exp-close tab)", []

    if check_frames:  # #110: before any "nothing to close": a stale frame reads as empty
        from backend.api.algo.expiry_frame_flags import report_degraded_position_frames
        report_degraded_position_frames(None, engine, None, {exchange}, stage="preclose:")

    all_expiring = engine.state.positions or []
    exch_positions = [p for p in all_expiring if (p.exchange or "").upper() == exchange]
    if not all_expiring:
        return None, []

    label = "MCX" if exchange == "MCX" else "NSE/NFO"
    section = await _v2_expiry_exchange_section(exchange, label, all_expiring)
    return section, exch_positions


def _v2_expiry_no_action_fallback(exchange: str) -> str:
    """The one shared "nothing needs closing" fallback line — used by
    `_v2_expiry_morning_preview()` only (the pre-close alert sibling,
    `_v2_expiry_preclose_alert_section()`, passes `None` straight
    through instead so its caller can skip sending any alert at all —
    see that function's own docstring).

    A genuinely-expiring-but-nothing-to-close exchange can never render
    a self-contradicting "No positions are expiring today" body under
    an alert title that fired precisely because something expires
    today — this wording says "need closing", never "are expiring",
    true in both the "nothing expires at all" and "expires but fully
    netted/OTM" cases `_v2_expiry_scan_and_render()`'s `None` covers."""
    return f"No {exchange} F&O positions need closing today — nothing to close."


async def _v2_expiry_preclose_alert_section(context: dict | None, exchange: str) -> str | None:
    """Render ONE exchange's expiry pre-close breakdown for
    `expiry-day-mcx-preclose-alert` / `expiry-day-nse-preclose-alert` —
    split 2026-11-26 from the single combined `expiry-day-preclose-
    alert` (see `metric_is_expiry_preclose_alert_window.py`'s module
    docstring for the live incident this fixes). Mirrors `_v2_expiry_
    morning_preview()`'s own shape exactly: takes an explicit single
    `exchange`, never a re-derived set, because the caller's own agent
    condition (`is_{mcx,nse}_expiry_preclose_alert_window`) already
    confirmed this exchange, and only this exchange, is genuinely
    within its own pre-close window right now — this function does not
    re-check that.

    `scan_positions()` (inside `_v2_expiry_scan_and_render`) makes real
    (cached, read-only) broker calls, so this must never run on every
    cycle tick, only once the cheap calendar/clock condition has
    already matched — same constraint the deleted combined function
    documented, unchanged by the split.

    2026-11-30 (operator: "if there are no positions on expiry no more
    alerts on the subject on the same day. if they are regular alert
    and action mechanism should kick in for those symbols") — UNLIKE
    `_v2_expiry_morning_preview()` (the morning-preview sibling, which
    renders `_v2_expiry_no_action_fallback()`'s "nothing to close"
    line), this function now returns `None` straight through when
    `_v2_expiry_scan_and_render()` finds nothing that needs closing,
    instead of rendering a "nothing to close" line. The caller
    (`_v2_reminder_line_with_expiry_breakdown`) propagates that `None`
    up to `_v2_send_rich_alert`, which skips sending ANY alert for this
    cycle — a re-firing-every-30-minutes "nothing to close" message was
    exactly the noise the operator asked to eliminate. A scan FAILURE
    still returns the "(position detail unavailable ...)" string (not
    `None`), so a real alert still goes out — fail loud, never silent,
    on a genuine error.

    No sticky/cached "already quiet today" flag is introduced: this
    re-runs `scan_positions()` fresh on every call, so a position
    entered mid-window is picked up normally on the agent's own next
    scheduled (cooldown-gated) check, at the same cadence as before
    this change — only the "nothing to close" MESSAGE is suppressed,
    the underlying fire/cooldown bookkeeping in `_ae_dispatch_survivor_
    entry` is untouched.

    Same-day follow-up: `_v2_reminder_line_with_expiry_breakdown()` now
    also routes `expiry-day-{mcx,nse}-itm-auto-close` through this exact
    function (see `_V2_PRECLOSE_EXCHANGE_BY_SLUG`) — that pair asks the
    identical "does anything need closing for this exchange right now"
    question, and previously sent its own bare, no-position-detail
    critical-tier line unconditionally every 15 minutes regardless of
    whether anything needed closing. The `expiry_auto_close` ACTION on
    those agents is untouched by this — it keeps running on every
    condition match via its own, separate `_action_live_expiry_auto_
    close()` call (and its own `scan_positions()` re-run), dispatched
    from `_ae_dispatch_survivor_entry` outside the alert-suppression
    block, so an empty alert-side scan never skips a real close."""
    result, exch_positions = await _v2_expiry_scan_and_render(exchange)
    if result is None and not exch_positions:
        # #113: the gate saw an open leg expiring today, the scan found none
        # on this exchange. That is a blind scan, never "nothing to close".
        from backend.api.algo.expiry_context_shim import expiry_context_shim
        from backend.api.algo.expiry_scan_guard import report_blind_scan
        return report_blind_scan(None, None, expiry_context_shim(context), {exchange},
                                 source="preclose_alert", scanned=[])
    from backend.api.algo.expiry_freeze_slice import cycle1_preflight  # R11: margin known at T-75
    extra = await cycle1_preflight(context, exchange, exch_positions) if result else None
    return f"{result}\n{extra}" if extra else result


async def _v2_expiry_morning_preview(context: dict | None, exchange: str) -> str | None:
    """Render ONE exchange's expiry morning preview for
    `expiry-day-mcx-morning-preview` / `expiry-day-nse-morning-preview`
    — same identification (`_v2_expiry_scan_and_render()`) as the
    pre-close sibling, `_v2_expiry_preclose_alert_section()` — framed
    as TENTATIVE: priced at today's opening LTP, not a final
    determination. Final staging for operator review happens later
    via the itm-auto-close sibling's own 60-minute-before-close
    window.

    Operator: "the morning mcx or nfo message, instead of just showing
    it is market close day, it should show the positions that need to
    be closed at that time" — "at that time" means at THIS message's own
    firing time/price, not a promise about what will still be true by
    close. The tentative framing line makes that explicit so the
    operator never mistakes a morning snapshot for a final determination.

    Takes an explicit single `exchange` ("MCX" or "NFO"), NOT a
    re-derived set — this is deliberately per-exchange (see
    `metric_is_expiry_morning_preview_window.py`'s own module docstring
    for why: two independent agents, one per exchange, because
    `_cycle_in_cooldown` gates at the agent level, so a shared agent
    firing for one exchange would block it from ever evaluating the
    other on a dual-expiry day).

    2026-11-30 (operator: "exp day for specific underlyings if they
    exists in positions") — prepends an "Expiring today: ROOT1, ROOT2"
    summary line naming EVERY held underlying this exchange has
    expiring today, not just the ones that genuinely need closing. The
    pre-close alert sibling intentionally omits a no-action leg
    entirely (see `_v2_expiry_exchange_section`'s own "omit, don't
    demote" docstring) — that rule is for the action-focused alert and
    is UNCHANGED here. The morning preview is a different agent with a
    different purpose (an informational once-a-day digest), so a held
    GOLD position that is fully netted (and therefore invisible in the
    Close:/Check: breakdown below) is still named here — without this
    line, a day where everything held is netted/OTM rendered only the
    generic "nothing to close" fallback with no underlying name at
    all, which is exactly the gap this line closes. No underlyings
    line is added when `exch_positions` is empty (nothing of this
    exchange is held and expiring at all) — the existing fallback
    wording already covers that case correctly.

    KNOWN LIMITATION, not fixed here (flagged, needs an operator
    decision): this function — and the agent condition that gates
    whether it ever runs at all
    (`is_{mcx,nse}_expiry_morning_preview_window`, ultimately
    `_is_exchange_expiring_exactly_today()`) — can only ever name a
    HELD underlying. There is no pure calendar signal in this codebase
    (independent of what the operator holds) for "is today genuinely
    this exchange's real expiry day" — every expiry-day token
    (`is_mcx_expiry_today`, `is_nse_expiry_today`,
    `_is_exchange_expiring_exactly_today`, `ExpiryEngine.scan_
    positions()`) walks `ctx.position_rows`/held positions only. On a
    day the operator holds ZERO positions in an exchange that
    genuinely has a listed contract expiring, this agent's own
    condition never becomes true, and NEITHER this function NOR its
    pre-close sibling ever fires — there is no generic "today is an
    NFO/MCX expiry day" mention on that day. Building a true
    calendar-only signal would need a new design (which underlying
    universe/cadence counts as "the" exchange's expiry — NSE's weekly
    index-option expiry vs MCX's per-commodity monthly expiry are not
    the same question) and is intentionally NOT invented here without
    an explicit operator decision on scope."""
    tentative = (
        "Tentative (priced at today's opening LTP) — final staging "
        f"happens 1 hour before {exchange}'s close."
    )
    section, exch_positions = await _v2_expiry_scan_and_render(exchange, check_frames=False)
    body = section if section is not None else _v2_expiry_no_action_fallback(exchange)
    underlyings = sorted({p.underlying for p in exch_positions if p.underlying})
    if underlyings:
        body = f"Expiring today: {', '.join(underlyings)}\n\n{body}"
    return tentative + "\n\n" + body


def _v2_table_bodies(agent, rows: list[dict]) -> tuple[str, str]:
    """(telegram, email) bodies for the generic table. A fire with nothing
    to tabulate (only a `not` match) still says which agent fired."""
    if not rows:
        line = f"{agent.name} — condition met"
        return line, f"<p>{html.escape(line)}</p>"
    from backend.shared.helpers.alert_utils import _tg_alert_body, _email_alert_body
    return _tg_alert_body(rows), _email_alert_body(rows)


def _v2_derive_kind(metric: str, op: str = '') -> str:
    """Map a metric token (+ its leaf operator) to its alert kind label.

    `cash`/`avail_margin` only classify as the dedicated negative_cash /
    negative_margin "floor breach" kinds when the leaf's own operator is a
    below-floor comparison (`<` / `<=`) — e.g. the real `loss-funds-negative`
    agent. Built-in schedule-only agents (market-open-nse, market-preclose-
    mcx) reuse `avail_margin` with an always-true `>=` leaf purely to drive
    their `fire_at_time` gate (see the comment above `_INFO_AGENTS`) — that
    is NOT a margin breach, so it must fall through to the same generic
    kind any other non-special metric gets, not be mislabeled as one.
    """
    if metric in ('cash',) and op in ('<', '<='):
        return 'negative_cash'
    if metric in ('avail_margin',) and op in ('<', '<='):
        return 'negative_margin'
    if '_rate_abs' in metric:
        return 'rate_abs'
    if '_rate_pct' in metric:
        return 'rate_pct'
    if metric.endswith('_pct') or metric == 'pnl_pct':
        return 'static_pct'
    return 'static_abs'


def _v2_enrich_position_alert(
    section: str, kind: str, scope_label: str,
    df_positions, alert_state, rate_window_min: int, rate_val,
    metric: str = '',
) -> tuple[list[dict], object]:
    """Compute optional position-alert enrichment fields.

    Returns (underlyings_breakdown, rate_val) after applying per-underlying
    breakdown and static-rate enrichment where applicable.

    Both enrichments read MARKET data (`df_positions`'s own `pnl` column
    for the breakdown; the `('positions', scope_label)` pnl_history
    bucket — market day P&L — for the static-rate readout). Suppressed
    entirely for `_THEORETICAL_LOSS_METRICS` (2026-11-28
    `loss-positions-total` redesign) — showing a market "by und:"
    breakdown or a market "rate:" readout next to a theoretical
    threshold would be misleading in exactly the way that redesign
    exists to avoid (see CLAUDE.md's dated entry).
    """
    underlyings_breakdown: list[dict] = []
    if metric in _THEORETICAL_LOSS_METRICS:
        return underlyings_breakdown, rate_val
    if section == 'Positions' and df_positions is not None:
        try:
            underlyings_breakdown = _v2_underlying_breakdown(df_positions, scope_label)
        except Exception as e:
            logger.warning(f"underlying breakdown failed: {e}")

    if (section == 'Positions' and rate_val is None and alert_state
            and kind in ('static_pct', 'static_abs')):
        try:
            rate_val = _v2_static_rate_enrichment(alert_state, kind, scope_label, rate_window_min)
        except Exception as e:
            logger.warning(f"static-alert rate enrichment failed: {e}")

    return underlyings_breakdown, rate_val


def _v2_match_to_alertrow(match: dict, *,
                          df_positions=None,
                          alert_state: dict | None = None,
                          rate_window_min: int = 10) -> dict:
    """
    Convert a v2 evaluator match into the alert-row dict shape consumed by
    alert_utils._tg_alert_body / _email_alert_body.

    Optional enrichment when caller supplies the kwargs:
      - df_positions: raw broker positions DataFrame. Drives the per-
        underlying breakdown surfaced under each Position alert.
      - alert_state: persistent state from background.py — carries
        `pnl_history` keyed by (section, scope). Lets us surface a
        rate-of-loss readout on STATIC position alerts (rate alerts
        already carry it via `rate_val`).
      - rate_window_min: how far back to walk pnl_history when computing
        the rate. Defaults to the engine's rate window.
    """
    scope_tok = match.get('scope', '') or ''
    metric    = match.get('metric', '') or ''
    op        = match.get('op', '')    or ''
    row       = match.get('row')      or {}
    value     = match.get('value')
    threshold = match.get('threshold')

    section     = _v2_derive_section(scope_tok)
    kind        = _v2_derive_kind(metric, op)
    pnl, pct    = _v2_extract_pnl_fields(row, section, metric, value)
    rate_val    = value if kind in ('rate_abs', 'rate_pct') else None
    thr_str     = _v2_format_threshold(kind, threshold)
    # Underlying-divergence feature — a `positions.any_underlying` row
    # carries no 'account' key at all (same reason `_latch_key`/
    # `_match_join_key` fall back to `underlying`), so the OLD
    # `row.get('account', 'TOTAL')` silently mislabeled every such alert
    # row as the generic 'TOTAL' scope instead of the real underlying
    # that fired. Every pre-existing scope still carries a real, truthy
    # `account` string, so this fallback changes nothing for them.
    scope_label = str(row.get('account') or row.get('underlying') or 'TOTAL')

    # Enrichment (per-underlying breakdown lookup, static-rate pnl_history
    # lookup) MUST use the REAL, unmasked `scope_label` — it's a join/
    # filter key against df_positions'/alert_state's own real account
    # codes, not display text. Masking happens ONLY on the value that
    # actually reaches the returned `scope` field below.
    underlyings_breakdown, rate_val = _v2_enrich_position_alert(
        section, kind, scope_label, df_positions, alert_state, rate_window_min, rate_val,
        metric=metric,
    )

    # Confirmed leak fix (2026-10): this was the single upstream point
    # where a per-account (non-TOTAL) breach alert's REAL broker account
    # code flowed into `scope`, unmasked, from here straight through
    # `_tg_alert_body`/`_email_alert_body` to Telegram/email/ntfy with no
    # masking call anywhere downstream — confirmed end-to-end (background.py/
    # broker_apis.py never mask the DataFrame's `account` column upstream;
    # `event_agents._gate_passes`, the only `mask_account_in_text()` call in
    # that module's dispatch path, never even runs for `RICH_ALERT_AGENT`,
    # whose action carries no `gate: True`). Masking ONCE here, after
    # enrichment (which needs the real code), means every downstream
    # consumer of this row's `scope` field gets the masked value for free —
    # no need to patch `_tg_alert_body`/`_email_alert_body`/anything else
    # that reads `scope` separately. `mask_account()` (not
    # `mask_account_in_text()`) is the correct helper here — `scope_label`
    # is a single discrete account value, not free-form text to scan;
    # `mask_account()` also passes 'TOTAL' through unchanged (its own
    # explicit special case), so the aggregate-row case is unaffected.
    from backend.shared.helpers.utils import mask_account
    masked_scope = mask_account(scope_label)

    expiry_detail = _v2_expiry_detail_for_row(scope_tok, row)

    return dict(
        section=section, scope=masked_scope, kind=kind,
        pnl=pnl, pct=pct, rate_val=rate_val, threshold=thr_str,
        underlyings_breakdown=underlyings_breakdown,
        expiry_detail=expiry_detail,
    )


def _ae_sort_alert_rows(rows: list[dict]) -> None:
    """Sort alert rows in-place: Holdings → Positions → Funds, TOTAL last.

    Extracted from _v2_send_rich_alert to remove inline sort logic."""
    order = {'Holdings': 0, 'Positions': 1, 'Funds': 2}
    rows.sort(key=lambda r: (order.get(r['section'], 9),
                              0 if r['scope'] != 'TOTAL' else 1,
                              r['scope']))


def _ae_group_alert_rows(rows: list[dict]) -> list[dict]:
    """Annotate alert rows (the `_v2_match_to_alertrow` dict shape) with
    same-cycle multi-leaf grouping info, keyed by (section, scope).

    Operator complaint: a cycle where several leaves of the same agent
    fire together for the same scope (e.g. loss-positions-total's
    day_val + day_pct + pnl_rate_abs, its most common real shape)
    rendered as N near-identical blocks, each repeating "POS TOTAL" and
    a value. This groups them under one header.

    NOT assumed identical — checked, not guessed: `_v2_extract_pnl_fields`
    derives `pnl` differently PER METRIC, not per scope — `day_val` reads
    `day_change_val` while every other Positions metric reads lifetime
    `pnl`; Funds reads the match's own threshold-compared `value`, which
    also differs per metric. A replay of the real 36-fire
    `loss-positions-total` history (14 days, prod `agent_events`) found
    EVERY multi-leaf group disagreed on pnl — zero agreed. So the header
    shows a shared pnl/pct ONLY when every member's own value genuinely
    matches; when they disagree, the header drops the number instead of
    arbitrarily picking one, and each subline carries its own value via
    `_tg_rule_line`'s `show_own_pnl` — the operator never loses a number,
    it just moves from the (non-existent) shared header onto the
    per-leaf line that already shows kind/threshold.

    Returns a NEW list of shallow-copied row dicts (does not mutate
    `rows` or any of its dict elements), same length and order, each
    carrying:
      _grp_size                    — member count sharing this (section, scope)
      _grp_is_first / _grp_is_last — position within its own group
      _grp_pnl_agrees              — True iff every member's pnl AND pct match
      _grp_underlyings_breakdown   — the group's breakdown, computed once
      _grp_rate_for_enrichment     — the group's "rate:" enrichment value,
                                      or None when a member's own kind is
                                      already rate_abs/rate_pct (that
                                      leaf's own subline already shows it)

    `_tg_alert_body`/`_email_alert_body` read these via `.get(key,
    <single-row default>)`, so a caller that passes raw, un-annotated
    rows (every pre-existing test; any future caller that skips this
    step) still renders correctly as N independent groups of 1 — byte-
    identical to the pre-grouping behavior. This function itself groups
    by a plain dict bucket (not by assuming adjacency), so it is correct
    even if a caller's rows for one (section, scope) aren't contiguous —
    though the one production caller (`_v2_send_rich_alert`) always
    sorts via `_ae_sort_alert_rows` first, which already makes them so.
    """
    buckets: dict[tuple, list[int]] = {}
    order: list[tuple] = []
    for idx, r in enumerate(rows):
        key = (r.get('section'), r.get('scope'))
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(idx)

    out = [dict(r) for r in rows]  # shallow copy — never mutate caller's dicts
    for key in order:
        idxs = buckets[key]
        members = [rows[i] for i in idxs]
        pnls = {m.get('pnl') for m in members}
        pcts = {m.get('pct') for m in members}
        agrees = len(pnls) == 1 and len(pcts) == 1

        # Enrichment is a scope-level fact, not a per-leaf one — both
        # `underlyings_breakdown` and the static-rate `rate_val` only
        # depend on (df_positions, scope_label), never on which metric
        # fired, so any member that carries one carries the same one.
        ub: list = []
        for m in members:
            if m.get('underlyings_breakdown'):
                ub = m['underlyings_breakdown']
                break
        has_rate_leaf = any(m.get('kind') in ('rate_abs', 'rate_pct') for m in members)
        rate_for_enrichment = None
        if not has_rate_leaf:
            for m in members:
                if m.get('rate_val') is not None:
                    rate_for_enrichment = m['rate_val']
                    break

        # expiry_detail is PER-LEAF, not a scope-level fact like
        # underlyings_breakdown above — two different members sharing
        # one (section, scope)=(Positions, account) group can genuinely
        # name two different expiring contracts (e.g. two unhedged legs
        # on the same account firing the same cycle). Collect every
        # distinct value, order-preserving, rather than taking only the
        # first member's.
        expiry_details: list[str] = []
        for m in members:
            d = m.get('expiry_detail')
            if d and d not in expiry_details:
                expiry_details.append(d)

        for pos, i in enumerate(idxs):
            out[i]['_grp_size'] = len(idxs)
            out[i]['_grp_is_first'] = (pos == 0)
            out[i]['_grp_is_last'] = (pos == len(idxs) - 1)
            out[i]['_grp_pnl_agrees'] = agrees
            out[i]['_grp_underlyings_breakdown'] = ub
            out[i]['_grp_rate_for_enrichment'] = rate_for_enrichment
            out[i]['_grp_expiry_details'] = expiry_details
    return out


def _ae_sim_notify_suppressed(agent, sim_mode: bool) -> bool:
    """Return True when sim_mode is active AND notify_during_run is off.

    When True the caller should return True early — noisy channels are
    suppressed but the audit trail remains intact.
    Extracted from _v2_send_rich_alert to reduce CC there."""
    if not sim_mode:
        return False
    try:
        from backend.shared.helpers.settings import get_bool
        if not get_bool("simulator.notify_during_run", False):
            logger.info(
                f"[SIM] notify_during_run=off — skipped TG/email for "
                f"agent {agent.slug}; event row + log line still written"
            )
            return True
    except Exception:
        pass
    return False


def _v2_rich_alert_custom_message(agent, eval_result, context: dict | None):
    """Return the first resolved ALERT `msg=` override that applies to
    this fire, or `None` if none of the agent's telegram/ntfy/email
    channels carry one.

    Bug fix (2026-10): `_v2_send_rich_alert` previously ALWAYS built its
    own generic kind/threshold table for telegram/email (and ntfy, which
    reuses the telegram body as plain text) — a channel's own `message`
    override (Sprint 6's plain-string `msg=`, or Part 2's `{"$given":
    name}` server-evaluated marker) was silently dropped for these three
    channels on every REAL cycle-agent fire, since `rich_sent=True`
    makes `dispatch()` skip exactly those three channels to avoid
    duplicate delivery (see `_ae_dispatch_survivor_entry`'s `skip`
    comment). Only log/websocket/inapp (which always run through
    `dispatch()` regardless) ever showed the real custom message. This
    made `msg=` effectively non-functional for the most common channels
    on the most common agent kind — fixed by checking for an override
    HERE, before the generic table is ever built, using the EXACT SAME
    `_tags_match()` gate and `{"$given": ...}` resolution
    (`events._resolve_given_message`) the ordinary `dispatch()` path
    already uses for its own custom-message grouping.

    Known limitation, by design of this function's existing single-
    shared-body architecture (ONE `tg_table`/`email_table_html` pair
    feeds telegram+ntfy+email uniformly via `RICH_ALERT_AGENT` — see
    `event_agents.py:_render_rich_alert`): if different channels on the
    SAME agent carry DIFFERENT custom messages, there's no way to show
    each channel its own text at this layer — the first match found
    (checked in telegram, ntfy, email order) wins for all three. This
    mirrors the existing single-body constraint, not a new one; true
    per-channel differentiation would need the same per-message-group
    splitting `events.py:dispatch()` already does for its own (non-rich)
    path, which is out of scope for this fix.

    Masking: this path sends free-form text (an operator-authored
    literal, or a GIVEN-computed value that could legitimately reference
    `account_id`) straight to Telegram/email/ntfy — text that, before
    this fix, NEVER reached those three channels at all (dispatch()
    skipped them whenever the rich path sent). The returned string is
    masked via `mask_account_in_text()` before returning — the SAME
    chokepoint `events.py:_describe_actions` already uses for its own
    free-form action-description text, per this codebase's "account
    masking used in all alerts" invariant.

    FIXED separate leak (2026-10, same commit as this override check,
    confirmed end-to-end from source to send before the fix):
    `background.py` (builds `sum_positions`/`df_margins`) and
    `broker_apis.py` (the broker fetch layer) never call `mask_account`/
    `mask_column` on the `account` column; `RICH_ALERT_AGENT`'s action
    carries no `gate: True`, so `event_agents._gate_passes()` — the only
    `mask_account_in_text()` call anywhere in that module's dispatch
    path — never even runs for it (`if not gated: return rec`
    short-circuit); `_send_channel()` then sent the renderer's tuple
    completely unmodified. So a per-account (non-TOTAL) breach alert
    rendered via the generic kind/threshold table shipped the REAL,
    unmasked broker account code to Telegram/email/ntfy. Fixed at the
    single upstream choke point instead of patching every renderer:
    `_v2_match_to_alertrow` now masks `scope` via `mask_account()`
    (the single-discrete-value helper — `scope` is one account code, not
    free text to scan) AFTER the enrichment lookups that still need the
    real unmasked code (`_v2_enrich_position_alert`'s df_positions/
    alert_state joins) — see that function's own inline comment. Every
    downstream consumer of a row's `scope` field (`_tg_alert_body`,
    `_email_alert_body`, the sort key in `_ae_sort_alert_rows`) gets the
    masked value for free.
    """
    if eval_result is None:
        return None
    from backend.api.algo.template_registry import resolve_events
    from backend.api.algo.events import _tags_match, _resolve_given_message
    from backend.shared.helpers.utils import mask_account_in_text

    channels = resolve_events(agent.events if isinstance(agent.events, list) else [])
    for wanted_channel in ("telegram", "ntfy", "email"):
        for ch in channels:
            if ch.get("channel") != wanted_channel or not ch.get("enabled", False):
                continue
            if not _tags_match(ch, eval_result):
                continue
            raw_message = ch.get("message")
            if not raw_message:
                continue
            resolved = _resolve_given_message(raw_message, agent, context)
            if resolved:
                return mask_account_in_text(resolved) or resolved
    return None


def _v2_exit_tp_short_option_sibling_lines(matches: list, context: dict | None) -> list[str]:
    """Sibling-leg lines for `exit-tp-short-option-90`'s own enrichment —
    "naked leg context" for an operator reviewing a staged close, since
    this condition fires PER LEG and a 90%-profit short leg could be one
    side of a spread.

    Groups `context["position_rows"]` by `row.get('underlying')` — the
    SAME key `scope_positions_any_underlying._scope_positions_any_
    underlying` groups by — so this can never silently disagree with
    that scope's own notion of "same underlying". That scope's own
    function is NOT called here: it collapses to one aggregate row per
    underlying (pnl/day_change_val/accounts only, no symbol list), which
    is the wrong shape for a per-leg "who else is open on this
    underlying" listing — only the grouping KEY is shared, deliberately
    re-read directly off `context["position_rows"]` instead.
    Excludes the firing leg itself (identified by account+tradingsymbol)
    from its own sibling list — a leg is not its own sibling. Also
    excludes a flat (`quantity == 0`) sibling row — a closed-out leg
    is not "naked leg context" an operator needs to see. Masks each
    account exactly once (`mask_account` is not idempotent).

    Returns an empty list when there is nothing to show (no `position_
    rows` on context, or every firing leg has no siblings) — the caller
    must render nothing extra in that case, not an empty header.
    """
    from backend.shared.helpers.utils import mask_account

    all_rows = (context or {}).get("position_rows") or []

    firing_identities = set()
    underlyings: set = set()
    for m in matches:
        row = (m or {}).get('row') or {}
        u = row.get('underlying')
        if u:
            underlyings.add(u)
        firing_identities.add((row.get('account'), row.get('tradingsymbol')))

    lines: list[str] = []
    for u in sorted(underlyings):
        siblings = [
            r for r in all_rows
            if r.get('underlying') == u
            and (r.get('account'), r.get('tradingsymbol')) not in firing_identities
            and (r.get('quantity') or 0) != 0
        ]
        if not siblings:
            continue
        for r in siblings:
            qty = r.get('quantity', 0)
            side = "SHORT" if (qty or 0) < 0 else "LONG"
            lines.append(
                f"  {u}: {mask_account(r.get('account') or '')} {side} "
                f"{abs(qty) if qty else 0} {r.get('tradingsymbol') or '?'}"
            )
    return lines


def _v2_exit_tp_short_option_enrichment(agent, matches: list, context: dict | None) -> str | None:
    """Enrichment block appended to `exit-tp-short-option-90`'s own rich
    alert (medium-tier, fires alongside the generic kind/threshold
    table — never replacing it, since that table carries the leg's real
    value against the 90% threshold). States the auto-release deadline
    and how to cancel, conditionally — this alert cannot know whether
    the hold-staging path (`_al_maybe_stage_agent_close_hold`, Sprint 3
    infra, left unmodified) actually staged anything this cycle: staging
    can be suppressed by an earlier operator cancel this session, by an
    already-HELD row, or refused by position verification. A concrete
    "auto-releases at HH:MM" claim would be a lie in those cases, so the
    phrasing is conditional throughout.

    Gated by slug in the caller — narrow by design, mirrors the existing
    `expiry-day-preclose-alert` precedent at this same call site.
    """
    timeout_min = getattr(agent, "release_timeout_minutes", None)
    deadline_phrase = (
        f"auto-releases {timeout_min} min after staging unless cancelled"
        if isinstance(timeout_min, int) and timeout_min > 0
        else "stays held until released by hand"
    )
    parts = [
        f"If staged for review, this close {deadline_phrase} — cancel "
        f"from Held Orders to keep the position open. (Skipped if "
        f"already held or cancelled this session.)"
    ]
    sibling_lines = _v2_exit_tp_short_option_sibling_lines(matches, context)
    if sibling_lines:
        parts.append("Other open legs on the same underlying:")
        parts.extend(sibling_lines)
    return "\n".join(parts)


def _v2_expiry_risk_alert_enrichment(agent, matches: list, context: dict | None) -> str | None:
    """Per-leg enrichment appended to `expiry-nfo-risk-alert`'s and
    `expiry-mcx-risk-alert`'s own rich alert — APPENDED, never
    replacing, the generic kind/threshold table (same convention as
    `_v2_exit_tp_short_option_enrichment` above; gated by slug at the
    `_v2_send_rich_alert` call site, mirroring that same precedent).

    2026-11-26 (operator: "too many alerts on the previous day of
    expiry of mcx. need to reduce it. make it informative.") — the
    generic table renders TOTAL-scoped/account-scoped kind+threshold
    rows with no symbol-level detail at all for these two agents
    (`positions.expiring_today.{nfo,mcx_unhedged}` matches carry a real
    per-leg `row`, but the generic renderer never surfaces
    tradingsymbol/account/DTE). This lists exactly which leg(s) matched,
    which account each sits in (masked), and how many days remain —
    so a reminder on the day before expiry reads as a concrete,
    actionable list rather than a bare threshold breach.

    Returns `None` for an empty `matches` list (same defensive
    convention as the exit-tp sibling above — not expected in practice,
    since this is only ever called from a branch that already fired).

    2026-11-26, same-day follow-up (operator: "in the alert message no
    need to repeat expiry date for each symbol row") — every leg that
    fires together typically shares the SAME expiry date (they're all
    "expiring soon" relative to the same lookahead window), so the
    original per-row "— expires in X.Xd" suffix repeated the identical
    date on every line. Legs are now GROUPED by their real expiry date
    (`datetime.date`, exact — not a repeated decimal day-count), with
    the date stated once in that group's own header line; the common
    case (one shared expiry date) therefore reads as one header plus a
    plain symbol list, with no per-row date repetition at all. A rare
    mixed-date fire (e.g. MCX+NFO legs expiring on different calendar
    days within the same lookahead window) still gets one header per
    distinct date, sorted soonest-first — never a single combined date
    misattributed to every leg.
    """
    matches = _v2_real_matches(matches)
    if not matches:
        return None

    from backend.api.algo.derivatives import days_to_expiry
    from backend.api.algo.grammar import _parsed_or_none
    from backend.api.helpers.fo_contract import contract_close_hm
    from backend.shared.helpers.utils import mask_account

    now = (context or {}).get("now")

    # (expiry_date_or_None) -> list of "- SYMBOL (account)" lines
    groups: dict = {}
    group_order: list = []
    seen: set = set()
    for m in matches:
        row = (m or {}).get('row') or {}
        sym = row.get('tradingsymbol') or '?'
        account = row.get('account') or ''
        key = (account, sym)
        if key in seen:
            # The condition's own suppression leaf is a second,
            # TOTAL-scoped leaf with no row of its own — `_eval_all`
            # can surface both leaves as separate matches for the same
            # firing leg (see `_v2_reminder_only_line`'s own docstring
            # for this exact mechanism). De-dup by identity so one
            # expiring leg renders exactly once here.
            continue
        seen.add(key)
        masked = mask_account(account) if account else '?'
        parsed = _parsed_or_none(sym)
        expiry_date = parsed.get('expiry') if parsed else None
        if expiry_date not in groups:
            groups[expiry_date] = []
            group_order.append(expiry_date)
        groups[expiry_date].append((sym, masked, row.get('exchange')))

    if not groups:
        return None

    # Header text matches each agent's own real classification — never
    # the generic "unhedged" phrasing for NFO, which fires on ITM
    # options or open futures with no netting/hedge concept at all
    # (see that agent's own `description`).
    slug = getattr(agent, 'slug', None)
    if slug == 'expiry-mcx-risk-alert':
        label = "Unhedged legs"
    elif slug == 'expiry-nfo-risk-alert':
        label = "ITM options / open futures needing action"
    else:
        label = "Legs needing attention"

    # Soonest expiry first; an unparseable (None) date sorts last.
    def _sort_key(d):
        return (d is None, d)

    sections: list[str] = []
    for expiry_date in sorted(group_order, key=_sort_key):
        rows = groups[expiry_date]
        date_phrase = ""
        if expiry_date is not None:
            try:
                first_exchange = rows[0][2]
                close_time = contract_close_hm(first_exchange, expiry_date, rows[0][0])
                if close_time is None:
                    close_time = (15, 30)
                d = float(days_to_expiry(expiry_date, ref=now, close_time=close_time))
                date_phrase = f" ({expiry_date.isoformat()}, in {d:.1f}d)"
            except Exception:
                # Best-effort only — a DTE formatting failure must
                # never drop the date header, it just loses the
                # trailing day-count.
                date_phrase = f" ({expiry_date.isoformat()})"
        header = f"{label}{date_phrase}:"
        lines = [f"- {sym} ({masked})" for sym, masked, _exch in rows]
        sections.append(header + "\n" + "\n".join(lines))

    return "\n\n".join(sections)


# 2026-11-30 follow-up — the itm-auto-close agents share the EXACT same
# "nothing needs closing right now for this exchange" question the
# pre-close-alert agents already answer via `_v2_expiry_preclose_alert_
# section()`; they previously fell through to the bare-`reminder_line`
# `else: breakdown = None` branch below and so sent their own critical-
# tier, no-position-detail line UNCONDITIONALLY every 15 minutes in the
# pre-close window, independent of whether anything actually needed
# closing (the "Known residuals, not in scope" note left by the
# preclose-alert fix, commit 7b1365410). Mapping, not two more copied
# `elif` blocks, so the four slugs that share this one "MCX"/"NFO"
# resolution stay a single branch for the CC gate.
_V2_PRECLOSE_EXCHANGE_BY_SLUG = {
    'expiry-day-mcx-preclose-alert': 'MCX',
    'expiry-day-mcx-itm-auto-close': 'MCX',
    'expiry-day-nse-preclose-alert': 'NFO',
    'expiry-day-nse-itm-auto-close': 'NFO',
}


async def _v2_reminder_line_with_expiry_breakdown(
    agent, reminder_line: str, context: dict | None,
) -> tuple[str, str] | None:
    """Returns (tg_body, email_html) for a reminder-only match, or
    `None` to tell the caller (`_v2_send_rich_alert`) to skip sending
    this alert ENTIRELY. Extracted from `_v2_send_rich_alert` to keep
    it under the CC gate.

    Expiry pre-close alert / itm-auto-close / morning preview only —
    the three reminder-agent PAIRS (six agents total, one per exchange
    each) with real per-position data to add. Never for the plain
    pre-close reminders (market-preclose-mcx-v2/market-preclose-nonmcx),
    which carry no position breakdown.

    Only the four pre-close-alert and itm-auto-close slugs (keys of
    `_V2_PRECLOSE_EXCHANGE_BY_SLUG`) can return `None` here, and only
    when `_v2_expiry_preclose_alert_section()` itself returns `None`
    (nothing needs closing right now for that exchange — see its own
    docstring, 2026-11-30 operator redesign, extended the same day to
    cover the itm-auto-close pair). The morning-preview siblings never
    return `None`: `_v2_expiry_morning_preview()` always renders real
    text (including an explicit "nothing to close" line), because that
    agent's whole purpose is the once-a-day "today is an expiry day"
    mention regardless of whether anything needs closing."""
    slug = getattr(agent, 'slug', None)
    from backend.api.algo.expiry_cycle_config import has_cycle_action
    if has_cycle_action(getattr(agent, 'actions', None)):
        return None  # #127: the cycle sends its own alert (alert=true, alert_lead)
    if slug in _V2_PRECLOSE_EXCHANGE_BY_SLUG:
        breakdown = await _v2_expiry_preclose_alert_section(
            context, _V2_PRECLOSE_EXCHANGE_BY_SLUG[slug],
        )
        if breakdown is None:
            return None
    elif slug == 'expiry-day-mcx-morning-preview':
        breakdown = await _v2_expiry_morning_preview(context, "MCX")
    elif slug == 'expiry-day-nse-morning-preview':
        breakdown = await _v2_expiry_morning_preview(context, "NFO")
    else:
        breakdown = None
    tg_body = reminder_line
    email_html = f"<p>{html.escape(reminder_line)}</p>"
    if breakdown:
        tg_body = f"{reminder_line}\n\n{breakdown}"
        email_html = (
            f"<p>{html.escape(reminder_line)}</p>"
            + "".join(f"<p>{html.escape(line)}</p>" for line in breakdown.split("\n"))
        )
    return tg_body, email_html
