"""Default-row close time per exchange from the `exchange_schedule` cache (GAP-80, #39).

One reader for "what time does this exchange's recurring session close", so the
YAML `market_segments` close (`hours_end` / last session `end`) is only the
COLD-CACHE FALLBACK. Reads the recurring default rows (date IS NULL) only, so
a special session / holiday override never changes the answer (the YAML readers
it replaces ignore them too). Returns None whenever the cache is cold or the
exchange has no gate with a session, and the caller then uses its YAML value, so a
cold cache reports exactly what it did before.

MCX is deliberately not answered by callers through this helper: its close is
date-dependent (US-DST rule, `mcx_dst_rule_close_time`) and one mutable default
row cannot answer for an arbitrary expiry date.
"""
from __future__ import annotations

from datetime import time
from typing import Optional

from backend.shared.exchanges import hours_group_for_exchange


def default_close_time(exchange: str) -> Optional[time]:
    try:
        from backend.api.helpers import exchange_clock as ec
        if not ec._CACHE or not exchange:
            return None
        gate = ec._exchange_to_gate(exchange)
        group = hours_group_for_exchange(exchange)
        if gate is None or group == "derivatives" or (group == "currency" and gate != "CURRENCY"):
            return None  # currency and F&O never take the stock gate's close
        closes = [r.close_time for r in ec._CACHE
                  if r.gate.upper() == gate.upper() and r.date is None
                  and r.open_time is not None and r.close_time is not None]
        return max(closes) if closes else None
    except Exception:
        return None
