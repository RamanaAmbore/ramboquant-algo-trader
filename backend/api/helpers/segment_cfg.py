"""Per-exchange session-config resolution shared by the pre-open pin and the
snapshot writers (GAP-66, GAP-74, #25).

Currency derivatives (CDS/BCD, registry `hours_group="currency"`) trade from
09:00 (`currency_hours` config), not the equity 09:15 session, although they
stay in the equity `market_segments` entry for margin/P&L mapping.
"""
from __future__ import annotations

from backend.shared import exchanges as _exchanges
from backend.shared.helpers.derivatives_hours import HOURS_KEY


def segment_cfg_for_exchange(exchange: "str | None") -> "dict | None":
    """Session config governing *exchange*'s trading hours; None if unknown."""
    from backend.shared.helpers.utils import config as _cfg
    exch = (exchange or "").upper()
    key = HOURS_KEY.get(_exchanges.hours_group_for_exchange(exch))
    if key and (own := _cfg.get(key, None)):
        return own
    for seg_cfg in (_cfg.get("market_segments", {}) or {}).values():
        seg_exch = (seg_cfg.get("holiday_exchange") or "NSE").upper()
        members = {e.upper() for e in (seg_cfg.get("exchanges") or [seg_exch])}
        if exch in members or exch == seg_exch:
            return seg_cfg
    return None


def currency_open(now=None) -> bool:
    """Is currency (CDS/BCD) trading now, by its own hours, holidays and date rows?
    For the "is anything open" readers: `market_segments` carries no currency entry."""
    from backend.shared.helpers.date_time_utils import _segment_is_open, timestamp_indian
    from backend.shared.helpers.utils import config as _cfg
    cur = _cfg.get("currency_hours", None)
    return bool(cur) and bool(_segment_is_open(cur, now or timestamp_indian()))


def snapshot_mid_session(exchange: str, market_open: bool, now=None) -> bool:
    """True when a snapshot row for *exchange* is taken mid-session (ltp not final).

    An exchange that sits in no `exchange_schedule` gate (BCD, NCO) is always
    "open" to `is_exchange_open` (fail-open), which stored a NULL EOD `ltp`
    forever (GAP-74); for those the exchange's own session config decides.
    """
    if not market_open:
        return False
    from backend.api.helpers import exchange_clock as _ec
    if not _ec._CACHE or _ec._exchange_to_gate(exchange) is not None:  # cold cache: schedule answer
        return _ec.is_exchange_open(exchange)
    cfg = segment_cfg_for_exchange(exchange)
    # Gate-less only when the schedule is loaded for the exchange's own segment
    # (a sibling has a gate) - otherwise the cache is partial, keep its answer.
    from backend.shared.helpers.utils import config as _cfg
    peers = [e for seg in (_cfg.get("market_segments", {}) or {}).values()
             if exchange.upper() in {x.upper() for x in (seg.get("exchanges") or [])}
             for e in seg["exchanges"] if e.upper() != exchange.upper()]
    if cfg is None or not any(_ec._exchange_to_gate(e) is not None for e in peers):
        return _ec.is_exchange_open(exchange)
    from backend.shared.helpers.date_time_utils import _segment_is_open, timestamp_indian
    return bool(_segment_is_open(cfg, now or timestamp_indian(), exchange=(exchange or '').upper()))
