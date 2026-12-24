#!/usr/bin/env python3
"""Market-hours check for webhook/deploy.sh (GAP-16, #25).

Exit codes: 0 = no segment open or the schedule could not be read (fail open),
10 = at least one segment is open (prints the open exchange list).

A deploy that restarts the API in market hours can lose the close summary or the
NAV window, and a conn-service restart deletes `kite_tokens.json` and forces a
fresh Kite login (GAP-37). deploy.sh always logs a WARNING when this exits 10;
it only DEFERS the restart when `DEPLOY_DEFER_IN_MARKET_HOURS=1`, which is off by
default because a deferred restart leaves new code on disk under a running old
process (operator decision, see docs/reference/market-hours-calendar.md).
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Iterable

OPEN_EXIT = 10
_CHECK = ("NSE", "NFO", "MCX", "CDS", "BCD", "NCO")


def open_exchanges(is_open, exchanges: Iterable[str] = _CHECK) -> list[str]:
    """Exchanges for which `is_open(exchange)` is true; a failing probe counts as closed."""
    out = []
    for ex in exchanges:
        try:
            if is_open(ex):
                out.append(ex)
        except Exception:
            continue
    return out


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    os.environ.setdefault("PYTEST_RUNNING", "")
    try:
        from backend.api.helpers import exchange_clock
        asyncio.run(exchange_clock.refresh())
        opened = open_exchanges(exchange_clock.is_exchange_open)
    except Exception as exc:  # schedule unreadable: never block a deploy on the guard
        print(f"market-guard: schedule unavailable ({type(exc).__name__}); assuming closed")
        return 0
    if opened:
        print("market-guard: open segments: " + ",".join(opened))
        return OPEN_EXIT
    print("market-guard: all segments closed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
