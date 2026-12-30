"""Shrink-only SSOT-pattern ratchet for backend source (hygiene push gate).

Counts, per file, patterns that bypass a single source of truth. A file may never exceed its allow-listed count
(backend/tests/ssot_guards.allowlist.json); an unlisted file must have 0. Existing violations are allow-listed at their
current counts. Regenerate (lowers only, refuses to raise or add):  UPDATE_SSOT_ALLOWLIST=1 pytest backend/tests/test_ssot_guards.py
"""
import json
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "hygiene"))
from hyglib import core  # noqa: E402

ALLOW = Path(__file__).with_name("ssot_guards.allowlist.json")

_XC = r"['\"](?:NSE|BSE|NFO|BFO|MCX|NCO|CDS|BCD)['\"]"
RULES = {
    # wall-clock helpers: use timestamp_indian()/trading-session helpers, never the host clock, in the API layer
    "naive_now": (("backend/api/",), re.compile(r"\b(?:date\.today\(\)|datetime\.now\(\))")),
    # 5xx details must not leak exception text
    "detail_str_e": (("backend/",), re.compile(r"detail\s*=\s*str\(\s*e\s*\)")),
    # exchange sets live in backend/shared/exchanges.py
    # (#44) also any tuple/list/set/frozenset literal of 3+ registered exchange codes, not only the NFO-first tuple shape
    "exchange_tuple": (("backend/",), re.compile(
        r"\(\s*['\"]NFO['\"]\s*,\s*['\"](?:BFO|MCX|NSE|BSE)['\"]"
        r"|[\(\[\{]\s*" + _XC + r"(?:\s*,\s*" + _XC + r"){2,}")),
    # silent swallow
    "except_pass": (("backend/",), re.compile(r"except Exception(?: as \w+)?:\s*\n\s*pass\b")),
    # fire-and-forget tasks must be retained (spawn_retained)
    "bare_create_task": (("backend/",), re.compile(r"asyncio\.create_task\(")),
    # (#187) a broker's previous close: routes read price and previous close from
    # helpers/price_for.py, never from a new `ohlc["close"]` read
    "ohlc_close": (("backend/api/",), re.compile(
        r"""ohlc\w*[^\n]{0,20}?(?:\.get\(\s*|\[\s*)['"]close['"]|\bclose_or_(?:none|zero)\(""")),
}
EXEMPT = ("backend/shared/exchanges.py", "backend/shared/helpers/tasks.py")


def count_source(src: str) -> dict:
    return {k: len(rx.findall(src)) for k, (_, rx) in RULES.items()}


def current_counts() -> dict:
    out = {}
    for p in (ROOT / "backend").rglob("*.py"):
        rel = str(p.relative_to(ROOT))
        if "/tests/" in rel or "__pycache__" in rel or rel in EXEMPT:
            continue
        src = p.read_text(errors="replace")
        for rule, (prefixes, rx) in RULES.items():
            if rel.startswith(prefixes):
                n = len(rx.findall(src))
                if n:
                    out[f"{rel}::{rule}"] = n
    return out


def _allow() -> dict:
    return json.loads(ALLOW.read_text()).get("counts", {}) if ALLOW.exists() else {}


if os.environ.get("UPDATE_SSOT_ALLOWLIST") == "1":
    cur = current_counts()
    ALLOW.write_text(json.dumps({"counts": core.ratchet_update(cur, _allow(), bootstrap=not ALLOW.exists())}, indent=2, sort_keys=True) + "\n")


@pytest.mark.parametrize("rule", sorted(RULES))
def test_no_new_ssot_offenders(rule):
    cur = {k: v for k, v in current_counts().items() if k.endswith(f"::{rule}")}
    bad = core.ratchet_violations(cur, _allow())
    assert not bad, f"new '{rule}' offenders (use the shared SSOT helper; the allow-list may only shrink): {bad}"


def test_counter_detects_each_rule():
    src = "x = date.today()\ndetail=str(e)\nt=('NFO','MCX')\ntry:\n    a()\nexcept Exception:\n    pass\nasyncio.create_task(f())\n"
    assert count_source(src) == {"naive_now": 1, "detail_str_e": 1, "exchange_tuple": 1, "except_pass": 1, "bare_create_task": 1, "ohlc_close": 0}


def test_allowlist_is_shrink_only_and_never_adds():
    with pytest.raises(ValueError):
        core.ratchet_update({"f::naive_now": 3}, {"f::naive_now": 2})
    with pytest.raises(ValueError):
        core.ratchet_update({"g::naive_now": 1}, {"f::naive_now": 2})


def test_exchange_rule_catches_set_list_and_frozenset_forms():
    """#44: the rule used to match only the NFO-first tuple shape."""
    for src in ("x = {'NSE', 'BSE', 'NFO', 'BFO', 'CDS'}", 'y = ["MCX", "NCO", "CDS"]',
                "z = frozenset({'NFO', 'BFO', 'NSE'})", "w = ('NSE', 'NFO', 'BSE', 'BFO')"):
        assert count_source(src)["exchange_tuple"] == 1, src
    assert count_source("t = ('NSE', 'BSE')")["exchange_tuple"] == 0  # a pair is not an exchange set


def test_ohlc_close_rule_catches_every_read_form():
    """#187: shrink-only count of broker previous-close reads."""
    for src in ('ohlc.get("close")', 'out[sym]["ohlc"]["close"]', '(q.get("ohlc") or {}).get("close")',
                "_ohlc['close']", "x = close_or_zero(q)"):
        assert count_source(src)["ohlc_close"] == 1, src
    assert count_source('bar.get("close")')["ohlc_close"] == 0
