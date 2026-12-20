"""Helpers shared by the broker adapters and the connection layer.

Pure extractions of logic that used to be copy-pasted between
`dhan.py`, `groww.py` (and `connections.py` for the flock poll). Nothing
here imports an adapter or `connections`, so every module can import it
without a cycle. Behaviour of each helper is identical to the inlined code
it replaced; callers keep their module-level names as thin wrappers where
tests or other modules import them.
"""

from __future__ import annotations

import fcntl
import time
from typing import Any, Callable

from backend.brokers.errors import BrokerInputError

#: Status strings (case-insensitive) a market-status probe row may use to
#: say "open". Shared by the Dhan and Groww probes.
OPEN_STATUS_STRINGS = frozenset({"OPEN", "TRADING", "ACTIVE", "Y", "YES", "TRUE"})


def refuse_amo(kwargs: dict, label: str) -> str:
    """Pop `variety` from `kwargs` and refuse AMO for adapters that don't
    route it. Returns the (lower-cased) variety when it is not AMO."""
    variety = str(kwargs.pop("variety", "regular") or "regular").lower()
    if variety in ("amo", "after_market", "after-market"):
        raise NotImplementedError(
            f"{label} adapter does not yet route AMO orders. Submit during "
            "market hours or route via the Kite-mirrored account."
        )
    return variety


def require_positive_qty(quantity: Any, label: str) -> int:
    """Return `quantity` as an int, refusing <= 0 / non-numeric BEFORE any
    SDK call (a zero-qty order is either a bug or a broker-side surprise)."""
    try:
        qty = int(float(quantity)) if quantity not in (None, "") else 0
    except (TypeError, ValueError):
        qty = 0
    if qty <= 0:
        raise BrokerInputError(
            f"{label} place_order: quantity={quantity!r} must be > 0; "
            f"refusing before any broker call.",
            broker=label.lower(),
        )
    return qty


def status_row_indicates_open(
    row: dict,
    target_codes: tuple[str, ...],
    seg_keys: tuple[str, ...],
    status_keys: tuple[str, ...],
) -> bool:
    """True when the row's segment is one of `target_codes` AND its status
    (bool, or a string in OPEN_STATUS_STRINGS) reads as open."""
    seg = ""
    for k in seg_keys:
        v = row.get(k)
        if v:
            seg = str(v)
            break
    if seg.upper() not in target_codes:
        return False
    st = None
    for k in status_keys:
        v = row.get(k)
        if v:
            st = v
            break
    if st is None:
        st = row.get(status_keys[0])
    if isinstance(st, bool):
        return st
    if isinstance(st, str):
        return st.upper() in OPEN_STATUS_STRINGS
    return False


def flat_status_row(data: dict, code: str, seg_key: str) -> dict | None:
    """One status row for segment `code` from a flat-dict-by-segment market
    status response (`{code: {...} | "OPEN" | True}`); None when absent or
    not a dict/str/bool. `seg_key` is the adapter's segment field name."""
    v = data.get(code) or data.get(code.lower())
    if isinstance(v, dict):
        return {seg_key: code, **v}
    if isinstance(v, (str, bool)):
        return {seg_key: code, "status": v}
    return None


def discover_sdk_method(sdk: Any, names: tuple[str, ...]) -> str | None:
    """First of `names` that `sdk` exposes (non-None attribute), else None."""
    return next((n for n in names if getattr(sdk, n, None) is not None), None)


def call_market_status_sdk(
    discover_on: Any, invoke_on: Any, names: tuple[str, ...], log: Any, label: str,
) -> Any | None:
    """Shared Dhan/Groww SDK market-status call. Discover the method name on
    `discover_on` (raw handle), invoke it on `invoke_on` (the same handle, or
    an auth-retry proxy). Returns the raw response, or None on miss/failure."""
    name = discover_sdk_method(discover_on, names)
    if name is None:
        return None
    try:
        return getattr(invoke_on, name)()
    except Exception as e:
        log.debug(f"{label} SDK call failed: {e}")
        return None


def market_status_from_response(
    resp: Any,
    exchange: str,
    mapping: dict[str, tuple[str, ...]],
    extract: Callable[[Any, tuple[str, ...]], list[dict] | None],
    row_open: Callable[[dict, tuple[str, ...]], bool],
) -> bool | None:
    """Shared tail of the Dhan/Groww `market_status()` probes.

    None = no response / unmapped exchange / unparseable shape (caller's
    next probe applies); True = ANY mapped segment reads open; False = all
    mapped segments read closed."""
    if resp is None:
        return None
    target_codes = mapping.get((exchange or "").upper())
    if not target_codes:
        return None
    rows = extract(resp, target_codes)
    if rows is None:
        return None
    return any(row_open(row, target_codes) for row in rows)


def first_float_or_none(*values: Any) -> float | None:
    """Coerce the first genuinely-present value to float; None (never a
    coerced 0.0) when every candidate is absent/None/empty-string."""
    for v in values:
        if v is None or v == "":
            continue
        try:
            return float(v)
        except (TypeError, ValueError):
            continue
    return None


def log_raw_keys_once(
    logged: set, account: str, label: str, raw: Any, log: Any,
) -> None:
    """One-time-per-account INFO log of a raw margins response's keys."""
    try:
        if account not in logged:
            logged.add(account)
            log.info(
                f"{label} margins[{account}] raw response keys: "
                f"{sorted((raw or {}).keys()) if isinstance(raw, dict) else type(raw).__name__}"
            )
    except Exception:
        pass


def margins_per_order(
    orders: list[dict], one: Callable[[dict], dict], log: Any, label: str,
) -> list[dict]:
    """Run a per-order margin call over `orders`; a failing order yields
    `{"total": None, "error": str, "raw": None}` (never a fake zero)."""
    out: list[dict] = []
    for o in orders:
        try:
            out.append(one(o))
        except Exception as e:
            log.warning(f"{label}.basket_order_margins failed for "
                        f"{o.get('tradingsymbol')}: {e}")
            out.append({"total": None, "error": str(e), "raw": None})
    return out


def flock_poll(
    fp: Any,
    flag: int,
    *,
    timeout_s: float,
    poll_s: float,
    timeout_exc: Callable[[], Exception],
) -> None:
    """Acquire `flock(flag | LOCK_NB)` on `fp`, polling every `poll_s`
    until `timeout_s` elapses, then raise `timeout_exc()`."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            fcntl.flock(fp.fileno(), flag | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise timeout_exc()
            time.sleep(poll_s)
