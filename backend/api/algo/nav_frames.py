"""DataFrame frame extractors and degraded-frame helpers split out of `nav.py`
(verbatim move, no behaviour change). `nav.py` re-exports every name here.
"""
from __future__ import annotations

import logging

import polars as pl

logger = logging.getLogger("backend.api.algo.nav")


def _funds_from_df(df) -> tuple[float, list[str]]:
    """Vectorized extraction of (cash_total, accounts) from a margins DataFrame.

    NAV cash term (v4): SOD cash (avail opening_balance) + `util
    option_premium`. Despite its name, that field is NOT long-only —
    confirmed live 2026-11-30 it goes NEGATIVE on a net-short-options
    book (e.g. -15.1L / -12.5L on two accounts holding mostly short
    NFO/MCX options), so it behaves as a NET premium figure (long
    debits positive, short credits negative), not a pure "cash spent
    on long options" debit as this docstring previously described.
    Mirrors the corrected comment on `routes/funds.py`'s `_COL_MAP`
    (same empirical finding, one data point, not confirmed against
    Zerodha's own field-level docs). See module docstring for why the
    term is used at all.

    Returns (cash_sum, list_of_account_strings).
    """
    if df is None or df.empty:
        return 0.0, []

    lf = pl.from_pandas(df, nan_to_null=True)

    # Resolve cash column — prefer "avail opening_balance", fall back to "cash".
    if "avail opening_balance" in lf.columns:
        cash_col = pl.col("avail opening_balance").cast(pl.Float64, strict=False).fill_null(0.0)
    elif "cash" in lf.columns:
        cash_col = pl.col("cash").cast(pl.Float64, strict=False).fill_null(0.0)
    else:
        cash_col = pl.lit(0.0)

    # Resolve premium column — prefer "util option_premium", fall back to "option_premium".
    if "util option_premium" in lf.columns:
        prem_col = pl.col("util option_premium").cast(pl.Float64, strict=False).fill_null(0.0)
    elif "option_premium" in lf.columns:
        prem_col = pl.col("option_premium").cast(pl.Float64, strict=False).fill_null(0.0)
    else:
        prem_col = pl.lit(0.0)

    cash_sum = float(
        lf.select((cash_col + prem_col).sum()).to_series()[0] or 0.0
    )

    accounts: list[str] = []
    if "account" in lf.columns:
        accounts = (
            lf.filter(
                pl.col("account").is_not_null()
                & (pl.col("account").cast(str) != "TOTAL")
                & (pl.col("account").cast(str) != "")
            )
            .select(pl.col("account").cast(str).unique())
            .to_series()
            .to_list()
        )

    return cash_sum, accounts


def _funds_kite_cash_from_df(df) -> tuple[float, list[str]]:
    """Kite-only per-account cash term for the NAV formula (2026-12-03
    fix — see nav.py module docstring's "Kite real-cash NAV fix"
    section): `opening_balance − option_premium`, the SIGN-FLIPPED
    sibling of `_funds_from_df()`'s informational `cash_total`
    (`opening_balance + option_premium`).

    Confirmed live 2026-12-03 against ZG0790/ZJ6294's real margins:
    `util option_premium` equals MINUS today's net option premium cash
    flow exactly (e.g. ZG0790 sold ₹7,86,950 of premium today —
    `avail opening_balance - avail cash` showed none of it yet, SOD
    cash was unchanged — while `util option_premium` read exactly
    −7,86,950). So `opening_balance` is this morning's cash BEFORE
    today's premium flow, and SUBTRACTING `option_premium` (a double
    negative on a short book) restores today's real premium receipt
    into the figure. `_funds_from_df()`'s `+option_premium` convention
    is UNCHANGED and must stay that way — it feeds the Dhan/Groww
    `v4_fallback` nav path (byte-identical, untouched by this fix) and
    the informational `cash`/`cash_total` display fields for every
    account, Kite included.

    Returns (cash_sum, accounts) — same shape as `_funds_from_df()`, so
    it can be used by `_accumulate_by_account()` identically.
    """
    if df is None or df.empty:
        return 0.0, []

    lf = pl.from_pandas(df, nan_to_null=True)

    if "avail opening_balance" in lf.columns:
        cash_col = pl.col("avail opening_balance").cast(pl.Float64, strict=False).fill_null(0.0)
    elif "cash" in lf.columns:
        cash_col = pl.col("cash").cast(pl.Float64, strict=False).fill_null(0.0)
    else:
        cash_col = pl.lit(0.0)

    if "util option_premium" in lf.columns:
        prem_col = pl.col("util option_premium").cast(pl.Float64, strict=False).fill_null(0.0)
    elif "option_premium" in lf.columns:
        prem_col = pl.col("option_premium").cast(pl.Float64, strict=False).fill_null(0.0)
    else:
        prem_col = pl.lit(0.0)

    cash_sum = float(
        lf.select((cash_col - prem_col).sum()).to_series()[0] or 0.0
    )

    accounts: list[str] = []
    if "account" in lf.columns:
        accounts = (
            lf.filter(
                pl.col("account").is_not_null()
                & (pl.col("account").cast(str) != "TOTAL")
                & (pl.col("account").cast(str) != "")
            )
            .select(pl.col("account").cast(str).unique())
            .to_series()
            .to_list()
        )

    return cash_sum, accounts


def _funds_null_cash_accounts(df) -> list[str]:
    """Return accounts in `df` whose cash figure (avail opening_balance /
    cash) is genuinely null — sibling to `_funds_from_df`, which
    `fill_null(0.0)`s this same column for arithmetic. Callers append an
    `_UNDERSTATED_TAG`-prefixed entry per account this returns, so a
    broker-confirmed missing cash figure defers the NAV write instead of
    silently landing as a confirmed ₹0 (2026-10 audit fix).

    Deliberately scoped to the CASH component only — NOT the premium
    column (`util option_premium` / `option_premium`). Groww's margins
    endpoint has no confirmed source field for option premium at all
    (see `groww.py:_groww_margin_utilised`'s docstring — "no confirmed
    Groww source field on this endpoint at all"), so a null premium
    there is a permanent, by-design limitation of that broker, not a
    per-cycle fetch gap. Tagging every Groww-account null premium as
    UNDERSTATED would mark every NAV snapshot for any firm with an
    active Groww account understated forever, defeating the entire
    purpose of the skip/force-write policy (see `_UNDERSTATED_TAG`'s own
    docstring) rather than catching a genuine gap. Dhan's `sodLimit`
    (mapped to `avail opening_balance`/cash) IS expected to be present
    on a healthy response, so a null there is the kind of "broker didn't
    tell us this cycle" gap this check exists to catch.
    """
    if df is None or df.empty or "account" not in df.columns:
        return []
    lf = pl.from_pandas(df, nan_to_null=True)
    if "avail opening_balance" in lf.columns:
        cash_col = pl.col("avail opening_balance")
    elif "cash" in lf.columns:
        cash_col = pl.col("cash")
    else:
        # No cash-ish column present at all — _funds_from_df already
        # treats this as a flat lit(0.0) for the whole frame, which is
        # a shape mismatch (not a per-account gap); not reported here.
        return []
    return (
        lf.filter(
            cash_col.is_null()
            & pl.col("account").is_not_null()
            & (pl.col("account").cast(str) != "TOTAL")
        )
        .select(pl.col("account").cast(str))
        .to_series()
        .to_list()
    )


def _positions_legs_from_df(df) -> tuple[float, float, list[str]]:
    """Vectorized extraction of (unrealised_sum, realised_sum, accounts)
    from a positions DataFrame — the shared core both `_positions_from_df`
    (v4, kept for backward compat / tests — see its own docstring) and the
    v5 split functions `_positions_unrealised_only_from_df` /
    `_positions_realised_only_from_df` build on, so the two legs are
    computed in exactly ONE vectorized pass regardless of which caller
    wants which slice.

      - unrealised: only for rows where quantity != 0 (broker-computed M2M —
        avoids the F&O notional-vs-value bug; legitimately 0 on flat rows).
      - realised: summed UNGATED (no qty filter). A same-day full exit has
        quantity == 0 but its realised P&L is exactly the value that used
        to go missing from v4's NAV if this leg were dropped entirely —
        gating it on qty != 0 would silently drop it. v5 moves this leg
        OUT of the NAV positions term and into `cumulative_realized_pnl`
        (see nav.py's module docstring) — this function itself is
        unchanged; only which caller does what with the realised leg
        differs.
    """
    if df is None or df.empty:
        return 0.0, 0.0, []

    lf = pl.from_pandas(df, nan_to_null=True)

    qty_col = (
        pl.col("quantity").cast(pl.Float64, strict=False).fill_null(0.0)
        if "quantity" in lf.columns
        else pl.lit(0.0)
    )
    unr_col = (
        pl.col("unrealised").cast(pl.Float64, strict=False).fill_null(0.0)
        if "unrealised" in lf.columns
        else pl.lit(0.0)
    )
    real_col = (
        pl.col("realised").cast(pl.Float64, strict=False).fill_null(0.0)
        if "realised" in lf.columns
        else pl.lit(0.0)
    )

    # Unrealised only where qty != 0 (matches original per-row guard);
    # realised summed ungated — see docstring.
    sums = lf.select(
        pl.when(qty_col != 0.0).then(unr_col).otherwise(pl.lit(0.0)).sum().alias("unr"),
        real_col.sum().alias("real"),
    )
    unr_total = float(sums["unr"][0] or 0.0)
    real_total = float(sums["real"][0] or 0.0)

    accounts: list[str] = []
    if "account" in lf.columns:
        accounts = (
            lf.filter(
                pl.col("account").is_not_null()
                & (pl.col("account").cast(str) != "")
            )
            .select(pl.col("account").cast(str).unique())
            .to_series()
            .to_list()
        )

    return unr_total, real_total, accounts


def _positions_from_df(df) -> tuple[float, list[str]]:
    """Vectorized extraction of (positions_mtm, accounts) from a positions
    DataFrame — the v4 combined leg (`unrealised[qty!=0] + realised`
    ungated). KEPT, UNCHANGED IN BEHAVIOUR, for backward compatibility and
    its existing test coverage (`test_nav_formula.py`, `test_nav_by_account.py`)
    — v5's `compute_firm_nav()` no longer calls this directly; it calls the
    two split functions below instead (`_positions_unrealised_only_from_df`
    feeds the NAV `unrealised_live` term, `_positions_realised_only_from_df`
    feeds the day-scoped-realised leg of `cumulative_realized_pnl`'s
    fallback — see nav.py's module docstring and
    `_fetch_realized_pnl_phase()`). Delegates to the shared
    `_positions_legs_from_df()` so there is exactly one vectorized
    computation of both legs, never two independently-maintained copies.
    """
    unr, real, accounts = _positions_legs_from_df(df)
    return unr + real, accounts


def _positions_unrealised_only_from_df(df) -> tuple[float, list[str]]:
    """v5: the OPEN-positions-only leg of the old combined `_positions_from_df`
    — `unrealised[qty!=0]`, with the `realised` leg DROPPED (it is replaced
    by `cumulative_realized_pnl`, fed in part by
    `_positions_realised_only_from_df` below). Same signature shape as
    `_positions_from_df` so `_accumulate_by_account()` can reuse it
    identically."""
    unr, _real, accounts = _positions_legs_from_df(df)
    return unr, accounts


def _positions_realised_only_from_df(df) -> tuple[float, list[str]]:
    """v5: the SAME-DAY-FULL-EXIT realised leg only — `realised` summed
    ONLY for rows where `quantity == 0`. Feeds
    `_fetch_realized_pnl_phase()`'s fallback/freshness-gap addition, never
    the NAV `unrealised_live` term.

    DELIBERATELY NOT the ungated `realised` leg `_positions_legs_from_df`
    computes for `_positions_from_df` (v4's own contract, unchanged) —
    `positions.realised` is NOT a "today only" delta; per the broker's
    own semantics (confirmed via `_positions_from_df`'s own pre-existing
    docstring, which calls `realised + unrealised` the position's
    lifetime `current_total_profit`), `realised` accumulates across every
    session a still-OPEN position (quantity != 0) has had a partial exit,
    reset only once that position fully flattens. A still-open position
    with a nonzero `realised` (a prior partial exit) would therefore
    re-report the SAME already-synced amount on EVERY subsequent day it
    stays open — and `_fetch_realized_pnl_phase()` would ADD that on top
    of `broker_pnl_history`'s historical sum every single day, double-
    counting it for as long as the position remains open past the
    account's last sync.

    Gating to `quantity == 0` bounds this to the one moment this value is
    least likely to already be double-counted: the exact day a position
    goes fully flat (the GOLD26NOV125000PE-style "same-day full exit"
    case `_positions_from_df`'s docstring already names). This does NOT
    fully eliminate the risk — a position with an EARLIER partial exit
    (already synced in a prior month) followed by a LATER final exit on
    a different day would still have its earlier portion re-added here —
    but it bounds the common case (a still-open position's running
    realised re-counted every single day it stays open) to a narrower,
    far rarer residual (a multi-partial-exit position whose final close
    happens to land after its own earlier exit was already synced).
    Flagged explicitly; not fully solvable without per-trade-date
    tracking, which is out of scope for this redesign.

    Same signature shape as `_positions_from_df` so `_accumulate_by_account()`
    can reuse it identically."""
    if df is None or df.empty:
        return 0.0, []

    lf = pl.from_pandas(df, nan_to_null=True)
    qty_col = (
        pl.col("quantity").cast(pl.Float64, strict=False).fill_null(0.0)
        if "quantity" in lf.columns
        else pl.lit(0.0)
    )
    real_col = (
        pl.col("realised").cast(pl.Float64, strict=False).fill_null(0.0)
        if "realised" in lf.columns
        else pl.lit(0.0)
    )
    real_total = float(
        lf.select(
            pl.when(qty_col == 0.0).then(real_col).otherwise(pl.lit(0.0)).sum()
        ).to_series()[0] or 0.0
    )

    accounts: list[str] = []
    if "account" in lf.columns:
        accounts = (
            lf.filter(
                pl.col("account").is_not_null()
                & (pl.col("account").cast(str) != "")
            )
            .select(pl.col("account").cast(str).unique())
            .to_series()
            .to_list()
        )

    return real_total, accounts


def _kite_nonoption_term(row: dict) -> float:
    """One row's contribution to the Kite positions M2M leg
    (`_positions_kite_mtm_from_df()`) for a NON-option row — a future,
    or any row `parse_tradingsymbol()` cannot classify. Isolated into
    its own function (2026-12-03 fix) so this choice can be swapped in
    ONE place without touching that function's classification logic.

    WORKING ASSUMPTION (2026-12-03, flagged UNVERIFIED — see nav.py
    module docstring's "Kite real-cash NAV fix" section and the dated
    docs/reference/nav-pnl.md entry for the diagnostic that settles it): NSE/MCX's
    daily cash settlement of futures MTM DOES separately credit/debit
    `avail opening_balance` for a carried position's PRIOR-day move —
    i.e. only TODAY's move is still "unsettled" and safe to add on top
    of SOD cash; a prior day's move is already in SOD and must not be
    re-added. Under this assumption:

      - `overnight_quantity == 0` (opened this session, no carry risk):
        `pnl` (since-entry) — identical to today-only M2M since there
        is no "entry before today" to double-count.
      - `overnight_quantity != 0` (carried from a prior session):
        TODAY-ONLY M2M — the row's native `m2m` field when present
        (the live-fetch path's raw, unmodified Kite column — see
        `_enrich_positions()`'s own docstring for why the original
        `m2m` column survives untouched post-enrichment), else
        `day_change_val` (the enriched/snapshot-persisted equivalent —
        see `_fetch_positions_from_snapshot()`'s own docstring for why
        this is the best available substitute when `m2m` itself isn't
        carried into `daily_book`), else falls through to `pnl` as a
        last resort when NEITHER today-only field is available (a
        synthetic/test frame missing all three — never silently 0).

    On 2026-12-03's live data this choice was UNTESTABLE either way:
    ZG0790's and ZJ6294's only two futures rows both had
    `overnight_quantity == 0` (opened same session), where `pnl == m2m
    == day_change_val` exactly — so this fix's reported before/after is
    unaffected regardless of which branch fires. If the diagnostic
    check in docs/reference/nav-pnl.md's dated entry shows `opening_balance` does NOT
    actually absorb a carried future's prior-day move, REVERT this
    function to always use `pnl` (the pre-2026-12-04 shape), since in
    that world today-only M2M would instead UNDER-count an unsettled
    carried position.

    Final fallback (no `pnl` key either — a synthetic/test frame):
    `unrealised + realised`, matching `_positions_legs_from_df()`'s own
    ungated `realised` leg — never a second, independently-derived
    formula.
    """
    try:
        overnight_qty = float(row.get("overnight_quantity") or 0.0)
    except (TypeError, ValueError):
        overnight_qty = 0.0

    if overnight_qty != 0.0:
        m2m = row.get("m2m")
        if m2m is not None:
            try:
                return float(m2m)
            except (TypeError, ValueError):
                pass
        dcv = row.get("day_change_val")
        if dcv is not None:
            try:
                return float(dcv)
            except (TypeError, ValueError):
                pass
        # Neither today-only field available — fall through to pnl below.

    pnl = row.get("pnl")
    if pnl is not None:
        try:
            return float(pnl)
        except (TypeError, ValueError):
            pass
    unr = row.get("unrealised")
    real = row.get("realised")
    try:
        return float(unr or 0.0) + float(real or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _positions_kite_mtm_from_df(df) -> tuple[float, list[str]]:
    """Kite-only per-account positions M2M leg for the NAV formula
    (2026-12-03 fix — see nav.py module docstring's "Kite real-cash NAV
    fix" section). Classifies each row via `parse_tradingsymbol()` (the
    existing, canonical F&O symbol parser — never a second,
    independently-maintained regex):

      - option (`kind == 'opt'`): `quantity × last_price` — the row's
        open market value, for ANY quantity, including a same-day-
        closed `quantity == 0` row (which correctly contributes 0 —
        its exit premium is already reflected in
        `_funds_kite_cash_from_df()`'s sign-flipped cash term; adding
        the row's `pnl` on top here would double-count it — confirmed
        live 2026-12-03: ZJ6294's closed GOLD26DEC125000PE reproduces
        the investigator's "True" NAV only when its `pnl` of +3,23,900
        is NOT separately added).
      - everything else (futures, or any row `parse_tradingsymbol`
        cannot classify as an option): `_kite_nonoption_term(row)` —
        see that function's own docstring for the isolated, flagged
        UNVERIFIED futures-settlement assumption.

    Returns (total, accounts) — same shape as `_positions_from_df()`,
    so `_accumulate_by_account()` can call it identically.
    """
    if df is None or df.empty:
        return 0.0, []

    from backend.api.algo.derivatives import parse_tradingsymbol

    total = 0.0
    for r in df.to_dict(orient="records"):
        sym = str(r.get("tradingsymbol") or "")
        parsed = None
        if sym:
            try:
                parsed = parse_tradingsymbol(sym)
            except Exception:
                parsed = None
        if parsed and parsed.get("kind") == "opt":
            qty = float(r.get("quantity") or 0.0)
            ltp = float(r.get("last_price") or 0.0)
            total += qty * ltp
        else:
            total += _kite_nonoption_term(r)

    accounts: list[str] = []
    if "account" in df.columns:
        accounts = sorted({
            str(a) for a in df["account"].dropna().unique()
            if str(a) and str(a) != "TOTAL"
        })
    return total, accounts


def _resolve_qty_col(lf):
    """Return the Polars expression for the quantity column in a holdings frame."""
    for c in ("quantity", "opening_qty", "opening_quantity"):
        if c in lf.columns:
            return pl.col(c).cast(pl.Float64, strict=False).fill_null(0.0)
    return pl.lit(0.0)


def _row_ltp(sym: str, lf, ticker) -> float:
    """Resolve LTP for a single symbol: ticker first, last_price column fallback."""
    lp = ticker.get_ltp_by_sym(sym) or 0.0
    if lp <= 0 and "last_price" in lf.columns:
        last_prices = lf.filter(
            pl.col("tradingsymbol") == sym
        ).select(
            pl.col("last_price").cast(pl.Float64, strict=False).fill_null(0.0)
        ).to_series()
        lp = float(last_prices[0]) if not last_prices.is_empty() else 0.0
    return lp


def _ltp_or_cv_fallback_sum(lf_no_ltp, ticker) -> float:
    """Sum qty × ticker_ltp when available, else sum cur_val.

    Used for holdings rows where last_price column is absent entirely.
    Ticker is tried first (market value); cur_val is the fallback when ticker
    has no entry (safer than returning 0 for genuine data we trust).
    """
    if lf_no_ltp.is_empty() or "tradingsymbol" not in lf_no_ltp.columns:
        return 0.0
    total = 0.0
    has_cv = "_cv" in lf_no_ltp.columns
    for row in lf_no_ltp.select(
        [c for c in ["tradingsymbol", "_qty", "_cv"] if c in lf_no_ltp.columns]
    ).to_dicts():
        sym = str(row.get("tradingsymbol") or "")
        qty = float(row.get("_qty") or 0.0)
        cv  = float(row.get("_cv") or 0.0) if has_cv else 0.0
        if not sym:
            continue
        lp = ticker.get_ltp_by_sym(sym) or 0.0
        total += (qty * lp) if lp > 0 else cv
    return total


def _ltp_fallback_sum(lf_need_ltp, ticker) -> float:
    """Sum qty × LTP for holdings rows that lack cur_val.

    Looks up each symbol in the ticker first; falls back to the
    last_price column when the ticker has no entry. Symbols with no
    usable price contribute 0 (under-estimate is safer than refusing).
    """
    if lf_need_ltp.is_empty() or "tradingsymbol" not in lf_need_ltp.columns:
        return 0.0
    total = 0.0
    for row in lf_need_ltp.select(["tradingsymbol", "_qty"]).to_dicts():
        sym = str(row.get("tradingsymbol") or "")
        qty = float(row.get("_qty") or 0.0)
        if not sym or qty == 0.0:
            continue
        lp = _row_ltp(sym, lf_need_ltp, ticker)
        if lp > 0:
            total += qty * lp
    return total


def _holdings_from_df(df, ticker) -> tuple[float, list[str]]:
    """Vectorized extraction of (holdings_mtm, accounts) from a holdings DataFrame.

    Uses cur_val when populated. Falls back to qty × LTP for rows where
    cur_val == 0 but qty > 0 (same logic as the original iterrows path).
    """
    if df is None or df.empty:
        return 0.0, []

    lf = pl.from_pandas(df, nan_to_null=True)

    qty_col = _resolve_qty_col(lf)
    cv_col = (
        pl.col("cur_val").cast(pl.Float64, strict=False).fill_null(0.0)
        if "cur_val" in lf.columns
        else pl.lit(0.0)
    )

    # Build _ltp and _has_ltp columns.
    # _has_ltp=False when the column is entirely absent (e.g. synthetic test frames,
    # holdings summaries) — in that case cur_val is trusted directly.
    # _has_ltp=True + _ltp<=0 means broker delivered an explicit zero/null LTP
    # (Dhan/Groww cold-cache), so cur_val is cost basis and needs ticker rescue.
    if "last_price" in lf.columns:
        ltp_col     = pl.col("last_price").cast(pl.Float64, strict=False).fill_null(0.0)
        has_ltp_col = pl.lit(True)
    else:
        ltp_col     = pl.lit(0.0)
        has_ltp_col = pl.lit(False)

    # Rows where both qty and cur_val are zero — skip (same as original).
    # For rows with cv == 0 but qty != 0 we fall back to LTP below.
    lf = lf.with_columns(
        qty_col.alias("_qty"),
        cv_col.alias("_cv"),
        ltp_col.alias("_ltp"),
        has_ltp_col.alias("_has_ltp"),
    ).filter(~((pl.col("_qty") == 0.0) & (pl.col("_cv") == 0.0)))

    if lf.is_empty():
        return 0.0, []

    # Four-way split:
    #   lf_good_cv   — cv != 0 AND last_price column present AND ltp > 0
    #                  → cur_val is a real market value; trust it
    #   lf_stale_ltp — cv != 0 AND last_price column present AND ltp <= 0
    #                  → cur_val is cost basis (Dhan/Groww cold cache);
    #                    route via ticker rescue; contribute 0 if no ticker
    #   lf_no_ltp_col — cv != 0 AND last_price column absent
    #                  → try ticker first (market value), else fall back to cv
    #   lf_zero_cv   — cv == 0 → existing ticker fallback path (unchanged)
    lf_good_cv = lf.filter(
        (pl.col("_cv") != 0.0) & pl.col("_has_ltp") & (pl.col("_ltp") > 0.0)
    )
    lf_stale_ltp = lf.filter(
        (pl.col("_cv") != 0.0) & pl.col("_has_ltp") & (pl.col("_ltp") <= 0.0)
    )
    lf_no_ltp_col = lf.filter(
        (pl.col("_cv") != 0.0) & ~pl.col("_has_ltp")
    )
    lf_zero_cv = lf.filter(pl.col("_cv") == 0.0)

    cv_sum = float(
        lf_good_cv.select(pl.col("_cv").sum()).to_series()[0] or 0.0
        if not lf_good_cv.is_empty() else 0.0
    )
    # stale-LTP and zero-cv need ticker rescue (contribute 0 if no ticker).
    lf_need_rescue = (
        pl.concat([lf_stale_ltp, lf_zero_cv])
        if not lf_stale_ltp.is_empty() and not lf_zero_cv.is_empty()
        else lf_stale_ltp if not lf_stale_ltp.is_empty()
        else lf_zero_cv
    )
    ltp_sum = _ltp_fallback_sum(lf_need_rescue, ticker)

    # No-ltp-col rows: ticker-first, then cv as fallback (not 0).
    no_ltp_col_sum = _ltp_or_cv_fallback_sum(lf_no_ltp_col, ticker)

    mtm = cv_sum + ltp_sum + no_ltp_col_sum

    accounts: list[str] = []
    if "account" in lf.columns:
        accounts = (
            lf.filter(
                pl.col("account").is_not_null()
                & (pl.col("account").cast(str) != "")
            )
            .select(pl.col("account").cast(str).unique())
            .to_series()
            .to_list()
        )

    return mtm, accounts


# Prefix marking an `errors` entry as UNDERSTATED — the leg genuinely
# contributed less than its real value this cycle (no LKG anywhere to
# freeze to), as opposed to an entry that's merely informational (e.g. an
# LKG-substituted account, whose contributed number IS correct, just
# slightly old). `compute_firm_nav()` filters on this prefix to build
# `snap["understated"]`, which is what `write_nav_snapshot()` gates its
# never-poison-a-clean-row check on — an informational-only degradation
# must never block a write (the number is trustworthy), while an
# understated leg always must (2026-09-27 council audit follow-up: an
# earlier version of this fix conflated both severities into the single
# `errors` list, which would have also blocked the write for the common
# "LKG worked fine" case).
_UNDERSTATED_TAG = "UNDERSTATED: "


def _substitute_degraded_frames(dfs: list, kind: str, errors: list[str]) -> list:
    """Detect per-account frames carrying a masked-failure shape
    (`attrs['fetch_failed']` — set by `broker_apis._fetch_*_local` on any
    per-account exception) and substitute the broker layer's own
    last-known-good frame in place of silently letting that account's NAV
    leg contribute a hard zero.

    This closes the exact gap docs/reference/broker-conn.md's "Staleness indicator freeze
    rule" documents for `positions.py`/`holdings.py`
    (`_is_positions_outage` / `_accounts_flagged_stale`): those routes
    detect the SAME `attrs['fetch_failed']` shape on the SAME per-account
    DataFrame contract `broker_apis.fetch_positions()` /
    `fetch_holdings()` / `fetch_margins()` produce — `nav.py` previously
    checked neither the attrs NOR the resulting `errors` list, so a
    transient single-account broker exception (which returns an EMPTY
    frame with `fetch_failed=True`, not a raised exception — the outer
    per-phase try/except never sees it) silently zeroed that account's
    cash/position/holdings leg with no operator-visible signal.

    Reuses `broker_apis._stale_substitute_frame` — the SAME helper the
    circuit-breaker-open / Dhan-interval-skip paths already call to
    freeze to LKG — rather than inventing a second cache. Two outcomes:

      • LKG exists → the substituted frame carries the account's real
        (if slightly stale) last-known values; it is used exactly like a
        normal successful fetch, and an informational entry is still
        appended to `errors` so `write_nav_snapshot()`'s `note` records
        the degradation even though the number itself is trustworthy.
      • No LKG anywhere (fresh restart / >24h offline) → the substitute
        is itself an empty `fetch_failed=True` frame; there is genuinely
        no last-known-good value to freeze to, so (matching
        positions.py's equivalent "account silently drops out of the
        sum, but is flagged" behaviour) the account contributes 0 and an
        `_UNDERSTATED_TAG`-prefixed entry is appended to `errors` —
        `compute_firm_nav()` filters this prefix into `snap["understated"]`,
        which is what actually gates `write_nav_snapshot()`'s decision to
        skip the write (see `_UNDERSTATED_TAG`'s own docstring).

    VERIFIED reachability (2026-09-27 council audit, empirically confirmed
    — not just inferred): `margins` frames are never routed through
    `broker_apis._apply_backfill_to_list`'s concat (holdings/positions
    are), so every per-account frame's attrs survive intact through
    `fetch_margins()` for BOTH full- and partial-outage shapes — this
    function's detection is fully reliable for margins.

    `positions`/`holdings` reliably preserve attrs ONLY for the
    ALL-accounts-failed shape (the same shape `_is_positions_outage`
    depends on — `_apply_backfill_to_list` returns the original
    per-account list untouched when every frame is empty). In a MIXED
    success/one-account-failure result, `_apply_backfill_to_list` filters
    the failed account's EMPTY frame out of `non_empty` before concat —
    empirically confirmed: the failed account leaves ZERO trace (no row,
    no attrs) in the combined single-element list this function receives,
    so this detection never fires for that shape and the leg silently
    contributes 0 with no error recorded, exactly the original bug
    pattern. Two sub-cases:
      • `positions` has its own R1 in-process substitution
        (`_fetch_positions_local`'s except/None branches already call
        `_stale_substitute_frame` BEFORE returning) — when an LKG
        exists, the substituted frame is non-empty and survives the
        `non_empty` filter with correct values already inline, so this
        gap does NOT apply there. It only applies when NO LKG exists
        anywhere (the substitute itself comes back empty).
      • `holdings` has no equivalent in-process substitution at all
        (`_fetch_holdings_local`'s except/None branches just set
        `fetch_failed=True` on an empty frame, unlike positions) — EVERY
        single-account holdings failure is unreachable by this function,
        LKG-available or not.
    This is a `backend/brokers/broker_apis.py` (`_apply_backfill_to_list`)
    reachability gap, not a `nav.py` one — flagged for the broker-layer
    owner rather than patched here (out of this module's domain). Suggested
    fix: `_apply_backfill_to_list` should stash failed account codes in
    `combined.attrs` (e.g. `attrs['partial_outage']`, mirroring
    `positions.py:_positions_partial_outage_accounts`'s existing
    convention) before returning, so callers above it can still see what
    was silently dropped.
    """
    from backend.brokers.broker_apis import _stale_substitute_frame

    out: list = []
    for df in (dfs or []):
        attrs = getattr(df, "attrs", {}) or {}
        if not attrs.get("fetch_failed"):
            out.append(df)
            continue
        acct = attrs.get("account")
        if not acct and not df.empty and "account" in df.columns:
            acct = df["account"].iloc[0]
        acct = str(acct) if acct else None
        if not acct:
            errors.append(f"{_UNDERSTATED_TAG}{kind}: fetch failed for an unidentified account")
            out.append(df)
            continue
        sub = _stale_substitute_frame(kind, acct)
        if sub.attrs.get("fetch_failed"):
            errors.append(f"{_UNDERSTATED_TAG}{kind}: {acct} fetch failed, no last-known-good available")
        else:
            since = sub.attrs.get("stale_since")
            logger.warning(
                f"nav: {kind} degraded for {acct} — serving last-known-good"
                + (f" (since {since})" if since else "")
            )
            errors.append(f"{kind}: {acct} degraded — served last-known-good")
        out.append(sub)
    return out


def _merge_accounts(accounts_in: list[str], new_accts: list[str]) -> None:
    """Append unique non-empty account codes from new_accts into accounts_in in place."""
    for a in new_accts:
        if a and a not in accounts_in:
            accounts_in.append(a)


def _accumulate_by_account(df, out: dict[str, float], from_df_fn, *extra_args) -> None:
    """Accumulate per-account totals into `out` by filtering `df` to each
    unique account and re-running the already-tested `from_df_fn` (one of
    `_funds_from_df` / `_positions_from_df` / `_holdings_from_df`) on that
    single-account subset.

    Deliberately reuses the exact same vectorized aggregation logic the
    firm total uses (unrealised qty!=0 gating, ticker-rescue fallback for
    holdings, etc.) instead of a parallel per-account formula — this is
    what makes `compute_firm_nav()`'s `by_account` breakdown structurally
    incapable of drifting from its own firm total: `sum(by_account) ==
    firm_total` by construction, not by convention.
    """
    if df is None or df.empty or "account" not in df.columns:
        return
    for acct in df["account"].dropna().unique():
        acct_s = str(acct)
        if not acct_s or acct_s == "TOTAL":
            continue
        sub = df[df["account"] == acct]
        chunk, _ = from_df_fn(sub, *extra_args)
        out[acct_s] = out.get(acct_s, 0.0) + chunk
