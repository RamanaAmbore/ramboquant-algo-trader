"""Ratchet, second half of #25 OBS-01 (#104): market-hour literals that the
`dtime(H, M)` / "HH:MM" counter in test_market_hour_literals.py cannot see.

Shapes counted per backend file (comments skipped):
  * bare (H, M) tuples with H 08..23 and a market-ish minute (the
    `close_time = (15, 30)` style),
  * `timedelta(hours=H` with H 08..23,
  * `.replace(hour=N` with N >= 1 (midnight anchors are not market hours),
  * `H*60` minute arithmetic with H 08..23.
Counts per file may only shrink (allow-list `market_hour_shapes_allowlist.json`,
a new baseline taken when the shapes were added); regenerate with
UPDATE_MARKET_SHAPE_ALLOWLIST=1 only after REMOVING literals. Use
exchange_clock / mcx_close_time / market_times instead.
"""
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLOW = Path(__file__).with_name("market_hour_shapes_allowlist.json")
EXEMPT = {
    "backend/shared/helpers/market_times.py",
    "backend/api/helpers/exchange_clock.py",
}
_H = r"(?:0?[89]|1\d|2[0-3])"
_SHAPES = [
    re.compile(r"\(\s*" + _H + r"\s*,\s*(?:0|5|15|30|45|55)\s*\)"),
    re.compile(r"timedelta\(\s*hours\s*=\s*" + _H + r"\b"),
    re.compile(r"\.replace\([^)]*\bhour\s*=\s*(?:0?[1-9]|1\d|2[0-3])\b"),
    re.compile(r"\b" + _H + r"\s*\*\s*60\b"),
]


def count_source(src: str) -> int:
    n = 0
    for line in src.splitlines():
        if line.lstrip().startswith("#"):
            continue
        n += sum(len(p.findall(line)) for p in _SHAPES)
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


if os.environ.get("UPDATE_MARKET_SHAPE_ALLOWLIST") == "1":
    cur, old = current_counts(), _allow()
    new = {k: (min(v, old[k]) if old and k in old else v) for k, v in cur.items() if not old or k in old}
    ALLOW.write_text(json.dumps(new, indent=2, sort_keys=True) + "\n")


def test_no_new_market_hour_shapes():
    allow = _allow()
    bad = {k: f"{v} > {allow.get(k, 0)}" for k, v in current_counts().items() if v > allow.get(k, 0)}
    assert not bad, f"new market-hour tuple/timedelta/replace/N*60 literal(s) (allow-list only shrinks): {bad}"


def test_counter_detects_each_shape_and_skips_midnight():
    assert count_source("c = (15, 30)") == 1
    assert count_source("d = now - timedelta(hours=20)") == 1
    assert count_source("n = now.replace(hour=3, minute=0)") == 1
    assert count_source("m = 9*60 + 15") == 1
    assert count_source("z = now.replace(hour=0, minute=0)") == 0
    assert count_source("# (15, 30)\nx = (3, 4)") == 0
