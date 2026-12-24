"""Per-key value checks for the settings PATCH route (GAP-70)."""
from __future__ import annotations

from datetime import date

from litestar.exceptions import HTTPException


def validate_extra_trading_days(raw: str) -> str:
    """`market.extra_trading_days` is a CSV of YYYY-MM-DD. A typo used to be
    skipped with a log line at read time, silently dropping a trading day;
    refuse it at save time instead and return the normalised CSV."""
    parts = [p.strip() for p in (raw or "").split(",") if p.strip()]
    bad = []
    good: list[str] = []
    for p in parts:
        try:
            good.append(date.fromisoformat(p).isoformat())
        except ValueError:
            bad.append(p)
    if bad:
        raise HTTPException(
            status_code=400,
            detail=f"market.extra_trading_days: not YYYY-MM-DD: {', '.join(bad)}",
        )
    return ",".join(good)


_VALIDATORS = {"market.extra_trading_days": validate_extra_trading_days}


def check_setting_value(key: str, value: str) -> str:
    fn = _VALIDATORS.get(key)
    return fn(value) if fn else value
