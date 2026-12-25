"""Dated file cache for the full instrument dump (GAP-53, operator 2026-12-25).

A fresh API process used to re-download every exchange's dump at +120 s. The
dump is now persisted to `.log/instruments_dump_<YYYY-MM-DD>.json` (per
checkout, so dev and prod never share one) and reused on restart when the file
is dated for the current IST session. No DB table or migration. A missing,
corrupt, empty or older-dated file is ignored (the caller downloads as before).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import msgspec

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_DIR = Path(__file__).resolve().parent.parent.parent.parent / ".log"
_PREFIX = "instruments_dump_"


def _path_for(day_iso: str) -> Path:
    return _DIR / f"{_PREFIX}{day_iso}.json"


def _today_iso() -> str:
    from backend.shared.helpers.date_time_utils import timestamp_indian
    return timestamp_indian().date().isoformat()


def save(result) -> bool:
    """Persist a non-empty `InstrumentsResponse` atomically (tmp + os.replace),
    pruning older dumps. Never raises."""
    try:
        day = getattr(result, "cycle_date", "") or ""
        if not day or not getattr(result, "count", 0):
            return False
        _DIR.mkdir(parents=True, exist_ok=True)
        target = _path_for(day)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_bytes(msgspec.json.encode(result))
        os.replace(tmp, target)
        for old in _DIR.glob(f"{_PREFIX}*.json"):
            if old != target:
                old.unlink(missing_ok=True)
        return True
    except Exception as e:
        logger.warning(f"instruments file cache: save failed: {e}")
        return False


def load_today(today_iso: Optional[str] = None):
    """The persisted dump when dated for today's session, else None."""
    from backend.api.routes.instruments import InstrumentsResponse
    day = today_iso or _today_iso()
    path = _path_for(day)
    try:
        if not path.is_file():
            return None
        result = msgspec.json.decode(path.read_bytes(), type=InstrumentsResponse)
    except Exception as e:
        logger.warning(f"instruments file cache: unreadable, ignoring: {e}")
        return None
    if result.cycle_date != day or not result.count or result.count != len(result.items):
        return None
    return result


def install_chain(store, result, chain_exch, logger) -> None:
    """Rebuild the chain expiries index from a dump (free filter, no broker call)."""
    import time as _time
    from backend.api.routes.instruments import _build_expiries_index, InstrumentsResponse as _IR
    items = [i for i in result.items if i.e in chain_exch]
    if not items:
        return
    store["instruments_chain"] = (_time.monotonic() + 86400,
        _IR(cycle_date=result.cycle_date, count=len(items), items=items))
    exp_idx = _build_expiries_index(items)
    store["instruments_chain_expiries"] = (_time.monotonic() + 86400, exp_idx)
    logger.info("Background: instruments_chain_expiries rebuilt - %d NFO+MCX rows, %d underlyings",
                len(items), len(exp_idx))
