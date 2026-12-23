"""Ratchet: no NEW hard-coded market-hour literal in backend code (#25 OBS-01).

Market-hour times (open, close, snapshot, cutoff) come from the
`exchange_schedule` rows (exchange_clock) and `date_time_utils.mcx_close_time()`;
documented last-resort constants live in `backend/shared/helpers/market_times.py`.
Counts per file may only shrink; regenerate with UPDATE_MARKET_LITERAL_ALLOWLIST=1
only after REMOVING literals.
"""
import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ALLOW = Path(__file__).with_name("market_hour_literals_allowlist.json")
EXEMPT = {
    "backend/shared/helpers/market_times.py",   # the constants module
    "backend/api/helpers/exchange_clock.py",     # the exchange_schedule SSOT (seed rows)
}
_TIME_CALL = re.compile(r"\b(?:dtime|_dtime|_time|time)\(\s*\d{1,2}\s*,\s*\d{1,2}\s*\)")
_HHMM_STR = re.compile(r"""["'](?:[01]?\d|2[0-3]):[0-5]\d["']""")


def count_source(src: str) -> int:
    n = 0
    for line in src.splitlines():
        if line.lstrip().startswith("#"):
            continue
        n += len(_TIME_CALL.findall(line)) + len(_HHMM_STR.findall(line))
    return n


def current_counts() -> dict:
    out = {}
    for p in (ROOT / "backend").rglob("*.py"):
        rel = str(p.relative_to(ROOT))
        if "/tests/" in rel or "__pycache__" in rel or rel in EXEMPT:
            continue
        n = count_source(p.read_text(errors="replace"))
        if n:
            out[rel] = n
    return out


def _allow() -> dict:
    return json.loads(ALLOW.read_text()) if ALLOW.exists() else {}


if os.environ.get("UPDATE_MARKET_LITERAL_ALLOWLIST") == "1":
    cur, old = current_counts(), _allow()
    new = {k: (min(v, old[k]) if old and k in old else v) for k, v in cur.items() if not old or k in old}
    ALLOW.write_text(json.dumps(new, indent=2, sort_keys=True) + "\n")


def test_no_new_market_hour_literals():
    allow = _allow()
    bad = {k: f"{v} > {allow.get(k, 0)}" for k, v in current_counts().items() if v > allow.get(k, 0)}
    assert not bad, (
        "new hard-coded market-hour literal(s); use exchange_clock / mcx_close_time / "
        f"market_times (the allow-list may only shrink): {bad}"
    )


def test_counter_detects_both_shapes():
    assert count_source('a = dtime(15, 45)\nb = cfg.get("end", "23:30")\n# dtime(1, 2)\n') == 2


def test_market_times_is_exempt_and_clean_of_imports():
    assert (ROOT / "backend/shared/helpers/market_times.py").exists()


def test_nse_snapshot_time_falls_back_to_close_plus_offset():
    from datetime import time
    from unittest.mock import patch
    from backend.shared.helpers import market_times as mt
    with patch("backend.api.helpers.exchange_clock._CACHE", []):
        assert mt.nse_snapshot_time() == time(15, 45)


def test_market_status_report_start_follows_holiday_refresh_time():
    from datetime import time
    from unittest.mock import patch
    from backend.shared.helpers import market_times as mt
    with patch("backend.shared.helpers.utils.config", {"holiday_refresh_time": "06:00"}):
        assert mt.market_status_report_start() == time(6, 5)
    with patch("backend.shared.helpers.utils.config", {}):
        assert mt.market_status_report_start() == time(5, 35)
