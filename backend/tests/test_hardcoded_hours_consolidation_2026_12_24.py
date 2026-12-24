"""GAP-80/81/84/85/87: one accessor per market-hour default (#25)."""
import re
from datetime import time
from pathlib import Path
from unittest.mock import patch

from backend.shared.helpers import market_times as mt

ROOT = Path(__file__).resolve().parents[2]


def test_segment_hours_defaults_custom_and_malformed():
    assert mt.segment_hours_str(None) == ("09:15", "15:30")
    assert mt.segment_hours({"hours_start": "09:00", "hours_end": "23:30"}) == (time(9), time(23, 30))
    assert mt.segment_hours({"hours_start": "bad"}) == (mt.NSE_OPEN, mt.NSE_CLOSE)


def test_no_repeated_equity_hour_fallbacks_outside_market_times():
    pat = re.compile(r"""\.get\(\s*["']hours_(?:start|end)["']\s*,\s*["']\d""")
    bad = []
    for p in (ROOT / "backend").rglob("*.py"):
        rel = str(p.relative_to(ROOT))
        if "/tests/" in rel or rel.endswith("market_times.py"):
            continue
        if pat.search(p.read_text(errors="replace")):
            bad.append(rel)
    assert not bad, bad


def test_holiday_refresh_time_reads_config_with_fallback():
    with patch("backend.shared.helpers.utils.config", {"holiday_refresh_time": "06:10"}):
        assert mt.holiday_refresh_time() == time(6, 10)
        assert mt.market_status_report_start() == time(6, 15)
    with patch("backend.shared.helpers.utils.config", {"holiday_refresh_time": "junk"}):
        assert mt.holiday_refresh_time() == time(5, 30)
    with patch("backend.shared.helpers.utils.config", {}):
        assert mt.holiday_refresh_time() == time(5, 30)


def test_holiday_refresh_metric_uses_accessor():
    from datetime import datetime
    from types import SimpleNamespace
    from backend.api.algo.grammar_tokens import metric_is_past_holiday_refresh as m
    fn = lambda c: m._metric_is_past_holiday_refresh(c, None)  # noqa: E731
    with patch("backend.shared.helpers.utils.config", {"holiday_refresh_time": "07:00"}):
        before = SimpleNamespace(now=datetime(2026, 12, 24, 6, 59))
        after = SimpleNamespace(now=datetime(2026, 12, 24, 7, 0))
        assert (fn(before), fn(after)) == (0.0, 1.0)


def test_seed_defaults_come_from_constants():
    from backend.shared.helpers.settings import SEEDS
    from backend.shared.helpers.claude_market_seeds import CLAUDE_MARKET_SEEDS
    d = {r[1]: r[3] for r in list(SEEDS) + list(CLAUDE_MARKET_SEEDS)}
    assert d["algo.expiry_check_time"] == mt.EXPIRY_CHECK_DEFAULT_STR == "09:20"
    assert d["market.claude_wait_until_ist"] == mt.CLAUDE_WAIT_DEFAULT_STR == "06:45"


def test_builtin_agent_fire_times_follow_helpers():
    from backend.api.algo.agent_engine_specs import BUILTIN_AGENTS
    by = {a["slug"]: a for a in BUILTIN_AGENTS}
    assert by["market-open-nse"]["fire_at_time"] == mt.NSE_OPEN_STR
    ms = [a for a in BUILTIN_AGENTS if a.get("fire_at_time") == mt.hhmm(mt.market_status_report_start())]
    assert ms


def test_post_midnight_guards_are_named():
    assert mt.POST_MIDNIGHT_GUARD == time(2, 0)
    assert (mt.HEDGE_WINDOW_START, mt.HEDGE_WINDOW_END) == (time(2, 30), time(4, 0))
    for rel in ("background_tasks/session_cycle.py", "background_tasks/post_market.py"):
        code = [l for l in (ROOT / "backend/api" / rel).read_text().splitlines()
                if "dtime(2, 0)" in l or "dtime(2, 30)" in l]
        assert all("`" in l or l.lstrip().startswith("#") for l in code), (rel, code)
