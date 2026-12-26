"""Funds endpoint — returns margins / cash / available margin per account."""

from datetime import datetime
from zoneinfo import ZoneInfo

import msgspec
import pandas as pd
import polars as pl
from litestar import Controller, Request, get
from litestar.exceptions import HTTPException
from backend.api.helpers.http_errors import internal_http_error
from backend.api.auth_guard import auth_or_demo_guard, should_mask_accounts
from backend.api.rbac import (
    cap_guard, resolve_role_from_connection, user_scope_for_connection, normalise_role,
)
from backend.api.cache import get_or_fetch, invalidate, peek, peek_stale
from backend.api.helpers.snapshot_gate import (
    closed_hours_or_broker, funds_same_trading_session_as_now, fresh_live_call_allowed,
)
from backend.api.helpers.funds_persist import persisting, prime_funds_cache_from_disk
from backend.api.routes.positions_helpers import _is_broker_outage
from backend.api.schemas import FundsResponse, FundsRow
from backend.brokers import broker_apis
from backend.shared.helpers.date_time_utils import timestamp_display
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account

logger = get_logger(__name__)

_TTL = 30
_IST = ZoneInfo("Asia/Kolkata")

_COL_MAP = {
    'avail opening_balance': 'cash',
    'avail cash':            'live_cash',       # current cash. NOT the same field as Kite's
                                                 # avail.live_balance (that includes collateral) —
                                                 # this reads avail.cash (direct funds) only.
    'net':                   'avail_margin',
    'util debits':           'used_margin',
    'util option_premium':   'option_premium',  # Kite's "options premium utilised" — despite its
                                                 # name, NOT long-only: confirmed live 2026-11-30
                                                 # this goes NEGATIVE on a net-short-options book
                                                 # (e.g. -15.1L on one account holding mostly short
                                                 # MCX/NFO options), so it behaves as a NET premium
                                                 # figure (long debits positive, short credits
                                                 # negative), not a pure "cash spent on long options"
                                                 # debit as earlier comments here described. Not
                                                 # confirmed against Zerodha's own field-level docs —
                                                 # inferred from this one empirical data point.
    'avail collateral':      'collateral',
}

_SUM_COLS = ['cash', 'live_cash', 'avail_margin', 'used_margin', 'option_premium', 'collateral']


def _stale_since_map(per_acct: list) -> dict[str, str]:
    """Build {account → 'HH:MM IST'} from LKG-substituted frames BEFORE
    concat (which drops DataFrame.attrs). Mirrors positions/holdings."""
    out: dict[str, str] = {}
    if not per_acct:
        return out
    for _df in per_acct:
        _ss = _df.attrs.get("stale_since")
        if not (_ss and not _df.empty and "account" in _df.columns):
            continue
        _acct = str(_df["account"].iloc[0])
        try:
            out[_acct] = datetime.fromtimestamp(float(_ss), tz=_IST).strftime("%H:%M IST")
        except Exception:
            pass
    return out


def _rename_broker_cols(df: pl.DataFrame) -> pl.DataFrame:
    """Rename broker column names to schema names per _COL_MAP."""
    rename = {k: v for k, v in _COL_MAP.items() if k in df.columns}
    return df.rename(rename)


def _append_total_row(df: pl.DataFrame, present: list[str]) -> pl.DataFrame:
    """Append TOTAL row after per-account rows.

    `present` is always a subset of `_SUM_COLS` — the funds-meaning
    columns that must preserve the missing-vs-zero distinction (see
    `_fetch`'s targeted-fillna comment). Per-account rows are passed
    through untouched (a genuinely-missing field stays a Polars null,
    not a coerced 0). Polars' `.sum()` already skips nulls by default
    (matches pandas `skipna=True` semantics), so a null on SOME accounts
    never poisons a TOTAL that has at least one real contributor — it's
    simply excluded, not treated as contributing 0. But `.sum()` over a
    column that is null on EVERY account returns 0.0, not null — that
    would fabricate a fake "confirmed zero" TOTAL row out of pure
    missing data (e.g. a single-account deployment on a broker that
    doesn't surface a field at all). Guard explicitly: TOTAL is null
    for a column unless at least one account has a real value. No
    trailing `.fill_nan(0).fill_null(0)` here: every selected column is
    funds-meaning, so there is nothing left that legitimately needs a
    0-default at this stage.
    """
    totals = df.select([
        pl.when(pl.col(c).is_not_null().any())
          .then(pl.col(c).sum())
          .otherwise(None)
          .alias(c)
        for c in present
    ]).with_columns(pl.lit('TOTAL').alias('account'))
    return pl.concat([df.select(['account', *present]), totals], how='diagonal')


def _available_cash(cash, option_premium):
    """The ONE definition of ``available_cash = cash - option_premium``.

    Accepts either Polars expressions (``_add_derived_columns``) or plain
    scalars (``_funds_rebuild_total_row``). A null/None source is coalesced
    to 0 — a display rollup degrades gracefully instead of propagating null
    into a non-nullable field.
    """
    if isinstance(cash, pl.Expr) or isinstance(option_premium, pl.Expr):
        return cash.fill_null(0) - option_premium.fill_null(0)
    return (cash or 0.0) - (option_premium or 0.0)


def _add_derived_columns(df_all: pl.DataFrame) -> pl.DataFrame:
    """Compute derived columns after TOTAL aggregation so the TOTAL row
    also carries correct derived values.

      available_funds = avail_margin  (broker's "net" — free for new trades)
      available_cash  = cash − option_premium  (SOD cash net of locked
                        long-option premiums)

    Unlike their source columns (avail_margin/cash/option_premium, which
    may now be a genuine null per the missing-vs-zero convention — see
    `_fetch`), these two are plain `float` fields on `FundsRow` (no
    `| None`), so a null source is coalesced to 0 here via `.fill_null(0)`
    — a convenience/display rollup is not itself a raw broker-confirmed
    value, so it degrades gracefully instead of propagating a null into
    a non-nullable field.
    """
    def _col(name):
        return pl.col(name) if name in df_all.columns else pl.lit(0.0)

    return df_all.with_columns([
        _col('avail_margin').fill_null(0).alias('available_funds'),
        _available_cash(_col('cash'), _col('option_premium')).alias('available_cash'),
    ])


def _stale_flag_map(df: pl.DataFrame) -> dict[str, bool]:
    """Read {account → True} for rows flagged account_stale (breaker OPEN)."""
    if 'account_stale' not in df.columns:
        return {}
    return {
        r['account']: bool(r['account_stale'])
        for r in df.select(['account', 'account_stale']).to_dicts()
        if r.get('account_stale')
    }


def _hydrate_row(
    r: dict, stale_map: dict[str, bool], stale_since: dict[str, str],
) -> dict:
    """Thread account_stale + account_stale_since onto a per-account row.
    TOTAL row never stale — leaves fields untouched."""
    acct = r.get('account', '')
    if acct == 'TOTAL':
        return r
    r['account_stale'] = stale_map.get(acct, False)
    if r['account_stale'] and acct in stale_since:
        r['account_stale_since'] = stale_since[acct]
    return r


def _fetch() -> FundsResponse:
    per_acct = broker_apis.fetch_margins()
    stale_since = _stale_since_map(per_acct)
    raw = pd.concat(per_acct, ignore_index=True)
    # broker_apis.fetch_margins swallows Kite HTTP errors internally and
    # returns empty per-account frames on outage. An empty concat result
    # means EVERY account's call failed — signal of an upstream outage,
    # not a real "no data" state. Raise with the marker text so the
    # route's _is_broker_outage detector flips us to a 503 + clear msg.
    if raw.empty:
        raise Exception("Broker (Kite) returned no margin data — upstream Bad Gateway / outage")

    # Missing-vs-zero convention (see CLAUDE.md "Alert evaluation and
    # latching"): a genuinely absent/unmapped funds field (Dhan/Groww
    # adapters return NaN for these via _dhan_num_or_none/_gf_or_none — see
    # backend/tests/broker/test_funds_missing_vs_zero.py) must survive
    # as a null all the way to the API response, not get silently
    # coerced to a broker-confirmed-looking 0. Exclude the
    # funds-meaning columns (_COL_MAP's broker-side keys — net,
    # avail cash, avail opening_balance, util debits, avail collateral,
    # util option_premium) from the blanket fillna; only fill OTHER
    # numeric columns (e.g. 'enabled', flattened sub-fields not in
    # _SUM_COLS) that don't carry alert/display meaning downstream.
    numeric_cols = raw.select_dtypes(include='number').columns
    fillable_cols = [c for c in numeric_cols if c not in _COL_MAP]
    if fillable_cols:
        raw[fillable_cols] = raw[fillable_cols].fillna(0)
    df = _rename_broker_cols(pl.from_pandas(raw))

    # Dtype-stability guard: pl.from_pandas can infer a Utf8/Object
    # dtype for a funds-meaning column whose only value across ALL
    # concatenated accounts is None (e.g. a single-account frame where
    # a Dhan/Groww adapter's _dhan_num_or_none/_gf_or_none returned
    # None for every row of that column — pandas keeps it as an
    # all-None `object` column instead of upcasting to float64, and
    # Polars in turn infers String rather than Float64). Cast the
    # funds-meaning columns to Float64 (null-preserving, strict=False)
    # so `_append_total_row`'s `.sum()` and `_add_derived_columns`'
    # arithmetic never encounter a non-numeric column — a numeric
    # string still round-trips correctly; only a genuine null stays null.
    _cast_cols = [c for c in _SUM_COLS if c in df.columns]
    if _cast_cols:
        df = df.with_columns([
            pl.col(c).cast(pl.Float64, strict=False) for c in _cast_cols
        ])

    present = [c for c in _SUM_COLS if c in df.columns]
    df_all = _add_derived_columns(_append_total_row(df, present))

    stale_map = _stale_flag_map(df)
    rows = [
        FundsRow(**_hydrate_row(r, stale_map, stale_since))
        for r in df_all.to_dicts()
    ]
    stale_accts = sorted(k for k, v in stale_map.items() if v)
    return persisting(FundsResponse(  # survives a restart on a closed day
        rows=rows,
        refreshed_at=timestamp_display(),
        stale_accounts=stale_accts,
    ))


def _empty_funds_response() -> FundsResponse:
    """Closed-hours, cross-session, no cached value: serve nothing rather
    than call the broker (see `_funds_snapshot_fn`)."""
    return FundsResponse(rows=[], refreshed_at=timestamp_display(), stale_accounts=[],
                         source="empty-cross-session", stale=True)


#: Raw broker-shaped fields summed into the TOTAL row — mirrors
#: `_SUM_COLS` exactly (the same raw columns `_append_total_row` sums
#: for the firm-wide TOTAL). The two DERIVED convenience fields
#: (`available_funds`, `available_cash`) are NOT summed here — like
#: `_add_derived_columns`, they are recomputed below from the summed
#: raw fields (`avail_margin`, `cash`, `option_premium`), never summed
#: independently.
_FUNDS_TOTAL_SUM_FIELDS = tuple(_SUM_COLS)


def _funds_rebuild_total_row(scoped_rows: list) -> FundsRow:
    """Recompute a TOTAL `FundsRow` from only the already-scoped
    (non-TOTAL) per-account rows — mirrors `_append_total_row`'s own
    missing-vs-zero semantics: a field stays `None` unless at least one
    scoped row has a real (non-null) value for it, matching Polars'
    `.sum()`-skips-nulls behaviour there instead of fabricating a
    "confirmed zero" out of pure missing data.
    """
    sums: dict[str, float | None] = {}
    for field in _FUNDS_TOTAL_SUM_FIELDS:
        vals = [getattr(r, field, None) for r in scoped_rows]
        real_vals = [v for v in vals if v is not None]
        sums[field] = (sum(real_vals) if real_vals else None)
    avail_margin = sums.get("avail_margin")
    cash = sums.get("cash")
    option_premium = sums.get("option_premium")
    return FundsRow(
        account="TOTAL",
        cash=cash,
        avail_margin=avail_margin,
        used_margin=sums.get("used_margin"),
        collateral=sums.get("collateral"),
        live_cash=sums.get("live_cash"),
        option_premium=option_premium,
        available_funds=(avail_margin or 0.0),
        available_cash=_available_cash(cash, option_premium),
    )


def _funds_scope_trader(resp: FundsResponse, allowed_set: set[str]) -> FundsResponse:
    """Narrow *resp* to a trader's allowed accounts.

    RBAC Wave 1 / W6 re-verification fix (2026-12-06): the TOTAL row in
    `resp.rows` is built by `_fetch()`/`_append_total_row` BEFORE this
    scoping ever runs, so it is a sum over EVERY account. The previous
    filter (`account in allowed_set or account == "TOTAL"`) kept that
    firm-wide TOTAL verbatim — leaking every out-of-scope account's
    cash/margin figures into a trader-scoped response. The TOTAL row is
    now REBUILT from only the scoped per-account rows
    (`_funds_rebuild_total_row`), matching the identical fix applied to
    `positions_helpers._apply_trader_scope` and
    `holdings._scope_and_mask_holdings`.

    `stale_accounts` never contains "TOTAL" (see `_hydrate_row` — the
    TOTAL row is skipped from `account_stale` tagging, and
    `_stale_flag_map` only records real per-account codes), so a plain
    intersection against `allowed_set` is sufficient there.
    """
    scoped_accounts = [
        r for r in resp.rows
        if str(getattr(r, "account", "")).upper() in allowed_set
        and str(getattr(r, "account", "")).upper() != "TOTAL"
    ]
    return msgspec.structs.replace(
        resp,
        rows=[*scoped_accounts, _funds_rebuild_total_row(scoped_accounts)],
        stale_accounts=[a for a in resp.stale_accounts
                        if str(a).upper() in allowed_set],
    )


def _funds_order_rows(resp: FundsResponse, order_map: "dict[str, int] | None") -> FundsResponse:
    """Per-account rows in display order, TOTAL last (copy, never mutates the cache)."""
    from backend.api.helpers.account_order import sort_by_account_order
    accts = [r for r in resp.rows if r.account != "TOTAL"]
    totals = [r for r in resp.rows if r.account == "TOTAL"]
    ordered = sort_by_account_order(accts, order_map, key=lambda r: r.account)
    return msgspec.structs.replace(resp, rows=[*ordered, *totals])


def _funds_mask_accounts(resp: FundsResponse) -> FundsResponse:
    """Mask account identifiers for non-admin callers — rows AND
    stale_accounts (copy-not-mutate so the shared cache doesn't end up
    holding masked codes — was the demo→signin lag bug).

    mask_account's UNREGISTERED fallback collides same-prefix accounts
    (e.g. DH6847/DH3747 both -> "DH####") — masking stale_accounts this
    way is intentionally conservative (a masked session may distrust a
    root it didn't strictly need to), matching the documented behavior
    in positions_helpers._apply_account_mask.
    """
    def _mask(row):
        if row.account == 'TOTAL':
            return row
        return msgspec.structs.replace(row, account=mask_account(row.account))
    return msgspec.structs.replace(
        resp,
        rows=[_mask(r) for r in resp.rows],
        stale_accounts=sorted({mask_account(a) for a in resp.stale_accounts}),
    )


async def order_margin_for(
    *, account: str, symbol: str, exchange: str, side: str, qty: int,
    product: str, order_type: str, price: float,
) -> dict:
    """Kite's required margin for one order, from a basket-margin dry run. Places nothing."""
    from backend.api.algo.actions_preflight import (
        _preflight_build_basket_orders, _preflight_fetch_basket_margin,
        _preflight_parse_basket_margin,
    )
    from asyncio import get_running_loop

    from backend.brokers import get_broker

    side_u = side.upper()
    exch = exchange.upper()
    if side_u not in ("BUY", "SELL") or qty <= 0 or not symbol:
        raise HTTPException(
            status_code=400,
            detail="side must be BUY or SELL, qty must be > 0, symbol is required",
        )
    broker = get_broker(account)
    orders = await _preflight_build_basket_orders(
        broker, exch, symbol, side_u, qty, order_type, product, "regular", price, None,
    )
    bm = await _preflight_fetch_basket_margin(broker, get_running_loop(), orders)
    if isinstance(bm, Exception):
        raise HTTPException(status_code=502, detail="Broker margin check unavailable")
    return {
        "account": account,
        "symbol": symbol,
        "exchange": exch,
        "side": side_u,
        "qty": qty,
        "product": product,
        "order_type": order_type,
        "required_margin": _preflight_parse_basket_margin(bm),
        "source": "kite_basket_margin",
    }


def _loaded_account_codes() -> set[str]:
    """Real account codes the broker layer has loaded (local connections, or
    the conn-service's list under cutover) — same source the order ticket's
    account dropdown uses."""
    from backend.brokers.connections import Connections
    codes = set(Connections().conn.keys())
    if not codes:
        from backend.brokers.client import is_cutover_on
        if is_cutover_on():
            from backend.brokers.client.remote_broker import list_remote_accounts
            codes = {r["account"] for r in list_remote_accounts() if r.get("account")}
    return codes


class FundsController(Controller):
    path = "/api/funds"

    # `/order-margin` is guarded with auth_or_demo_guard (same as the quote
    # routes the order ticket also calls) and only accepts a REAL loaded
    # account code — masked demo codes are rejected, so the route can never
    # be used to probe arbitrary accounts. 2026-12-17 audit.
    @get("/order-margin", guards=[auth_or_demo_guard])
    async def get_order_margin(
        self, request: Request, account: str, symbol: str, exchange: str, side: str, qty: int,
        product: str = "MIS", order_type: str = "MARKET", price: float = 0.0,
    ) -> dict:
        # Demo (anonymous) callers only ever hold masked codes and cannot
        # trade, so a real code from them is a probe, not a ticket.
        if getattr(request.state, "is_demo", False):
            raise HTTPException(status_code=403, detail="Sign in required")
        if account not in _loaded_account_codes():
            raise HTTPException(status_code=400, detail="Unknown account")
        try:
            return await order_margin_for(
                account=account, symbol=symbol, exchange=exchange, side=side, qty=qty,
                product=product, order_type=order_type, price=price,
            )
        except HTTPException:
            raise
        except Exception:
            logger.exception("order-margin dry run failed")
            raise HTTPException(status_code=502, detail="Margin check unavailable")

    # RBAC Wave 1 / W6 fix (2026-12-06) — see PositionsController's own
    # comment in positions.py for the full exploit/fix rationale. Unlike
    # Positions/Holdings (single-route controllers, guarded at the
    # controller level), FundsController also carries `/order-margin`
    # (above) which is a Wave 2 item — this guard is route-level, scoped
    # to `/` (get_funds) only.
    @get("/", guards=[cap_guard("view_all_books")])
    async def get_funds(
        self, request: Request, fresh: bool = False, skip_ltp: bool = False,
    ) -> FundsResponse:
        # ?skip_ltp=1 accepted as a no-op — funds have no LTP concept, but
        # the RefreshButton fans this parameter out to every book route
        # (positions/holdings/funds) during both-markets-closed clicks so
        # the API surface stays uniform. See RefreshButton.svelte.
        _ = skip_ltp  # accepted, ignored — funds already broker-authoritative
        try:
            # ?fresh=1 — operator-requested refresh bypasses all gates and
            # forces a live broker call regardless of market hours.
            if fresh and not await fresh_live_call_allowed():
                # Closed in a DIFFERENT session (weekend/holiday): a live call
                # would cache weekend-reset margins that NAV pairs with the
                # frozen prior-session positions. Serve the gated path instead
                # (keeps the stale entry; `invalidate` is skipped).
                fresh = False
            if fresh:
                invalidate("funds")
                # Also drop the raw-DataFrame cache so the refetch below
                # sees fresh broker state (matches positions / holdings).
                try:
                    from backend.brokers.broker_apis import (
                        _raw_cache_invalidate, dhan_next_poll_clear,
                        _use_conn_service,
                    )
                    _raw_cache_invalidate("margins")
                    # Reset the Dhan interval gate so ?fresh=1 bypasses
                    # cold/warm cadence and always hits the broker.
                    # Under conn-service the _dhan_next_poll dict lives in
                    # conn_service's process — proxy the reset over UDS.
                    if _use_conn_service():
                        from backend.brokers.client.api import dhan_poll_reset_remote
                        await dhan_poll_reset_remote()
                    else:
                        dhan_next_poll_clear()
                except Exception:
                    pass
                resp = await get_or_fetch("funds", _fetch, ttl_seconds=_TTL)
            else:
                # Canonical snapshot gate. When market is closed, snapshot_fn
                # is called instead of broker_fn. snapshot_fn uses peek() —
                # the in-process TTL cache — because daily_book stores funds in
                # a nested Kite-shape payload (segment → available/utilised
                # sub-dicts) that requires re-running the full rename/aggregate
                # pipeline to reconstruct FundsResponse. Using the hot TTL
                # cache as the snapshot avoids re-implementing that pipeline
                # and is equivalent for the closed-hours use case.
                # fallback_to_snapshot_on_broker_error=True: if the broker
                # returns zero/empty margins off-market (post-settlement
                # clearing), the last known cache value is served instead.
                async def _funds_snapshot_fn() -> FundsResponse:
                    cached = peek("funds")
                    if cached is not None:
                        return cached
                    # Cache cold — funds has no DB snapshot source (unlike positions/holdings).
                    # Call the broker ONLY while still in the same trading
                    # session as the last close. In a different closed
                    # session (weekend/holiday) a live call returns
                    # weekend-reset margins, and get_or_fetch would cache
                    # them where NAV (`_fetch_funds_phase`) then pairs them
                    # with the frozen prior-session positions snapshot.
                    if await funds_same_trading_session_as_now():
                        return await get_or_fetch("funds", _fetch, ttl_seconds=_TTL)
                    stale = peek_stale("funds") or prime_funds_cache_from_disk()
                    if stale is not None:
                        return stale
                    return _empty_funds_response()

                async def _funds_broker_fn() -> FundsResponse:
                    return await get_or_fetch("funds", _fetch, ttl_seconds=_TTL)

                resp, _source = await closed_hours_or_broker(
                    exchange="NSE",
                    snapshot_fn=_funds_snapshot_fn,
                    broker_fn=_funds_broker_fn,
                    fallback_to_snapshot_on_broker_error=True,
                    route_key="funds",
                )
            # Horizontal scoping (slice 5) — trader sees only their
            # assigned_accounts. Firm-wide roles untouched. TOTAL row
            # is always preserved so the page-level rollup remains
            # meaningful even after a scoped filter.
            role = normalise_role(resolve_role_from_connection(request))
            if role == "trader":
                allowed, _ = await user_scope_for_connection(request)
                allowed_set = {str(a).upper() for a in (allowed or [])}
                resp = _funds_scope_trader(resp, allowed_set)
            from backend.api.helpers.account_order import load_account_order_map
            resp = _funds_order_rows(resp, await load_account_order_map())
            # Account-ID masking — admin/designated only see raw codes.
            if should_mask_accounts(request):
                return _funds_mask_accounts(resp)
            return resp
        except Exception as e:
            logger.error(f"Funds API error: {e}")
            if _is_broker_outage(e):
                raise HTTPException(
                    status_code=503,
                    detail="Broker (Kite) is temporarily unavailable. Try again shortly.",
                )
            raise internal_http_error(e, context="funds")
