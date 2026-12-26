"""
Pure parameter / row / message helpers for the live-order action handlers.

Moved verbatim from actions_live.py (no behaviour change); actions_live re-exports
every name. This module never imports from actions_live.
"""

from backend.shared.exchanges import exch_or_default
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.actions_live")


def _al_modify_build_kwargs(params: dict) -> dict:
    """Build the kwargs dict for modify_order from action params.

    `agent_grammar.yaml`'s `modify_order` params_schema documents
    `new_qty` / `new_price` / `new_trigger` as the canonical field names
    (alongside `account` / `broker_order_id`), but this handler has
    always actually read `quantity` / `price` / `trigger_price` instead
    — a schema/behavior mismatch flagged by a 2026-10 audit. An agent
    written to match the documented schema silently did nothing in live
    mode (no error — the params it set were just never read). Fixed:
    the schema-documented key is now checked FIRST (using `is not None`
    semantics, matching this function's existing convention) with the
    original internal key name kept as a fallback so any
    already-authored agent using either vocabulary still works.
    `order_type` / `validity` have no schema-documented alias — they are
    internal-only knobs, unchanged.
    """
    kwargs: dict = {}
    for schema_field, legacy_field, kwarg in (
        ("new_qty",     "quantity",      "quantity"),
        ("new_price",   "price",         "price"),
        ("new_trigger", "trigger_price", "trigger_price"),
    ):
        v = params.get(schema_field)
        if v is None:
            v = params.get(legacy_field)
        if v is not None:
            kwargs[kwarg] = v
    for field in ("order_type", "validity"):
        v = params.get(field)
        if v is not None:
            kwargs[field] = v
    return kwargs


def _al_positions_to_rows(df) -> "list[dict]":
    """Convert a DataFrame of positions to a list of dicts.

    Returns an empty list when df is None, empty, or conversion fails.
    """
    if df is None or (hasattr(df, "empty") and df.empty):
        return []
    try:
        return df.to_dict(orient="records")
    except Exception as e:
        logger.error(
            f"[LIVE] chase_close_positions: could not read df_positions: {e}"
        )
        return []


def _al_positions_filter(rows: list, scope_accts: "str | list[str] | set[str] | None") -> list:
    """Apply account scope filter and drop zero-qty rows. `scope_accts`
    may be a single account string (legacy 'account' scope) or an
    iterable of accounts (2026-10-31 — 'role'/'user' scope, see
    `_al_resolve_scope_accounts`); either form narrows to rows whose
    account matches.

    `None` or an empty string -> no filter at all, every row kept
    (today's pre-existing 'no account given' convention). A non-string
    iterable is checked via `is not None`, NOT truthiness -- an explicit
    empty list/set (a role/user query that resolved to zero accounts)
    must narrow to ZERO rows, never silently fall through to "keep
    everything" the way a bare `elif scope_accts:` would (the exact
    falsy-empty-collection trap this app's own CLAUDE.md repeatedly
    flags elsewhere)."""
    if isinstance(scope_accts, str):
        if scope_accts:
            rows = [r for r in rows if str(r.get("account")) == scope_accts]
    elif scope_accts is not None:
        allowed = {str(a) for a in scope_accts}
        rows = [r for r in rows if str(r.get("account")) in allowed]
    return [r for r in rows if int(r.get("quantity") or 0) != 0]


def _al_parse_failure_row(
    p: dict,
) -> "tuple[str, str, str, int, str, float]":
    """Extract chase-failure fields from a position row dict.

    Returns (acct, symbol, exchange, qty, side, ltp).
    """
    acct     = str(p.get("account", ""))
    symbol   = str(p.get("tradingsymbol", ""))
    exchange = exch_or_default(p.get("exchange"))
    qty_raw  = int(p.get("quantity") or 0)
    qty      = abs(qty_raw)
    side     = "SELL" if qty_raw > 0 else "BUY"
    ltp      = float(p.get("last_price") or p.get("close_price") or 0)
    return acct, symbol, exchange, qty, side, ltp


def _al_expiry_context_shim(context: dict | None):
    """Thin delegator to the shared `expiry_context_shim()`
    (2026-11-24, audit finding #18) — kept as its own name/module
    location purely so existing callers/imports/tests in this module
    are unaffected. Previously a byte-identical duplicate of
    `agent_engine.py:_v2_expiry_context_shim`, deliberately copy-pasted
    instead of imported to avoid a circular import between this module
    and `agent_engine.py`. The real body now lives in
    `expiry_context_shim.py`, which neither module needs to import the
    other to reach — see that module's own docstring for the 2026-11-23
    `.now`-omission incident this duplication once let slip through."""
    from backend.api.algo.expiry_context_shim import expiry_context_shim
    return expiry_context_shim(context)


def _al_agent_close_hold_message(
    account: str, symbol: str, exchange: str, side: str, qty: int, reason: str,
) -> str:
    """Build the action-required alert body (content only — no header).

    2026-11-08 audit fix (item 4) — this used to build its own origin
    header via `format_notification_header(...).splitlines()[0]`, which
    discarded the timestamp line. Header construction is now the
    renderer's job (`event_agents.py:_render_agent_close_hold`), the
    same producer/renderer split every other converted alert in this
    file follows, so the full header (identity + timestamp) survives.

    The account is masked explicitly here — `_AccountMaskFilter`
    (log_store.py) masks only `record.msg`/`exc_text`, never an `extra`
    dict's own values, and this body is passed through `extra['body']`,
    not the logged message string. `mask_account` is called exactly
    once (it is not idempotent — a double-mask of an already-masked
    value is wrong)."""
    from backend.shared.helpers.utils import mask_account
    masked_account = mask_account(account)
    return (
        f"{masked_account} {side} {qty} {symbol} ({exchange}) staged for "
        f"release, not placed — {reason}"
    )


def _al_resolve_release_timeout_minutes(agent) -> "int | None":
    """`agent.release_timeout_minutes` only if it is a genuine positive
    int — never a bare truthiness check (a MagicMock test double would
    auto-vivify a truthy, non-int attribute). `0` and any non-positive
    value resolve to `None` ("never auto-releases"), matching `hold_
    record`'s own "else None" convention — there is no meaningful
    "auto-release after 0 minutes"."""
    v = getattr(agent, "release_timeout_minutes", None)
    return v if isinstance(v, int) and v > 0 else None
