"""#125 (G17): every close-cycle time is an offset from the resolved close.

Part 1 drives the cycle for a 23:30, a 23:55, a 15:30 and a special-session
close and asserts every fire time moves with the close. Part 2 is a ratchet:
no new clock literal ((h, m) tuple, hour= keyword, time() call, "HH:MM"
string, bare minute constant) in the close-cycle modules. Counts may only
shrink; regenerate with UPDATE_EXPIRY_CLOCK_ALLOWLIST=1 after REMOVING one.
"""
import ast
import inspect
import json
import os
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_cycle_offsets as off
from backend.api.algo import expiry_cycles as ec, expiry_terminal_check as tc
from backend.api.algo.grammar_tokens import metric_is_expiry_preclose_alert_window as aw
from backend.api.algo.grammar_tokens import metric_is_expiry_preclose_close_window as cw

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[2]
DAY = date(2026, 12, 31)
CLOSES = {"mcx_dst": ("MCX", time(23, 30)), "mcx_winter": ("MCX", time(23, 55)),
          "nfo": ("NFO", time(15, 30)), "special": ("MCX", time(19, 0))}
EXPECTED_MIN = {"preclose_alert": -75, "release_halt_check": -75, "auto_close": -70,
                "cycle2_place": -25, "urgent_alert": -10, "post_close_report": 5,
                "devolve_backfill": 30}


def _close(t):
    return datetime.combine(DAY, t, tzinfo=IST).astimezone(timezone.utc)


def _in_window(exchange, mins, lead):
    with patch.dict(aw._MINUTES_UNTIL_CLOSE_RESOLVERS, {exchange: lambda c, r: float(mins)}, clear=True), \
         patch.object(aw, "_is_exchange_expiring_exactly_today", return_value=True):
        return exchange in aw._expiry_preclose_exchanges(SimpleNamespace(), None, lead)


@pytest.mark.parametrize("name", list(CLOSES))
def test_every_step_is_the_close_plus_its_offset(name):
    close = _close(CLOSES[name][1])
    sched = off.cycle_schedule(close)
    assert set(sched) == set(EXPECTED_MIN)
    for step, mins in EXPECTED_MIN.items():
        assert sched[step] == close + timedelta(minutes=mins), step


def test_schedules_differ_only_by_the_close_shift():
    base = off.cycle_schedule(_close(CLOSES["mcx_winter"][1]))
    for name, (_x, t) in CLOSES.items():
        shift = _close(t) - _close(CLOSES["mcx_winter"][1])
        other = off.cycle_schedule(_close(t))
        assert all(other[s] - base[s] == shift for s in base), name


@pytest.mark.parametrize("name", list(CLOSES))
def test_real_gates_fire_at_the_scheduled_instants(name):
    exchange, t = CLOSES[name]
    close = _close(t)
    sched = off.cycle_schedule(close)

    def mins(step, delta=0.0):
        return (close - sched[step]).total_seconds() / 60.0 + delta
    # pre-close alert agents and the auto-close agents (window metrics)
    assert _in_window(exchange, mins("preclose_alert"), off.alert_lead_minutes)
    assert not _in_window(exchange, mins("preclose_alert", 0.5), off.alert_lead_minutes)
    assert _in_window(exchange, mins("auto_close"), off.close_lead_minutes)
    assert not _in_window(exchange, mins("auto_close", 0.5), off.close_lead_minutes)
    # the two close cycles
    assert ec.current_cycle(mins("auto_close", 0.5)) is None
    assert ec.current_cycle(mins("auto_close")) == 1
    assert ec.current_cycle(mins("cycle2_place", 0.5)) == 1
    assert ec.current_cycle(mins("cycle2_place")) == 2
    assert ec.cycle_window_utc(1, close) == (sched["auto_close"], sched["cycle2_place"])
    assert ec.cycle_window_utc(2, close) == (sched["cycle2_place"], close)
    # terminal escalation
    assert tc.phase_for(sched["urgent_alert"] - timedelta(seconds=1), close) is None
    assert tc.phase_for(sched["urgent_alert"], close) == "urgent"
    assert tc.phase_for(sched["post_close_report"] - timedelta(seconds=1), close) is None
    assert tc.phase_for(sched["post_close_report"], close) == "post"


def test_window_tokens_are_bound_to_the_setting_not_a_constant():
    def gf(pre, auto):
        return lambda key, default=0.0: {"expiry.preclose_alert_before_close_min": pre,
                                         "expiry.auto_close_before_close_min": auto}.get(key, default)
    with patch("backend.shared.helpers.settings.get_float", gf(50.0, 40.0)):
        assert _in_window("MCX", 50, off.alert_lead_minutes)
        assert not _in_window("MCX", 51, off.alert_lead_minutes)
        assert ec.current_cycle(41) is None and ec.current_cycle(40) == 1
        with patch.dict(aw._MINUTES_UNTIL_CLOSE_RESOLVERS, {"MCX": lambda c, r: 51.0}, clear=True), \
             patch.object(aw, "_is_exchange_expiring_exactly_today", return_value=True):
            assert aw._metric_is_mcx_expiry_preclose_alert_window(SimpleNamespace(), None) == 0.0
            assert cw._metric_is_mcx_expiry_preclose_close_window(SimpleNamespace(), None) == 0.0
        with patch.dict(aw._MINUTES_UNTIL_CLOSE_RESOLVERS, {"MCX": lambda c, r: 40.0}, clear=True), \
             patch.object(aw, "_is_exchange_expiring_exactly_today", return_value=True):
            assert aw._metric_is_mcx_expiry_preclose_alert_window(SimpleNamespace(), None) == 1.0
            assert cw._metric_is_mcx_expiry_preclose_close_window(SimpleNamespace(), None) == 1.0
    assert aw.ALERT_LEAD_MINUTES == 75 and cw.CLOSE_LEAD_MINUTES == 70     # defaults only


def test_auto_close_action_and_devolve_backfill_read_the_offsets():
    from backend.api.algo import actions_live
    from backend.api.background_tasks import session_cycle
    assert "close_lead_minutes as CLOSE_LEAD_MINUTES" in inspect.getsource(
        actions_live._action_live_expiry_auto_close)
    src = inspect.getsource(session_cycle)
    assert 'offset_minutes("expiry.devolve_backfill_after_close_min")' in src
    assert "timedelta(minutes=30)" not in src


def _special_rows(close_t, *, is_open=True, on=DAY):
    return [SimpleNamespace(date=on, is_open=is_open, close_time=close_t)]


def test_special_session_close_wins_in_the_one_resolver():
    from backend.api.algo import expiry
    regular = off.resolved_close_utc("MCX", DAY)
    assert regular.astimezone(IST).time() in (time(23, 30), time(23, 55))
    with patch("backend.api.helpers.exchange_clock._exchange_to_gate", return_value="MCX"), \
         patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date",
               return_value=_special_rows(time(19, 0))):
        special = _close(time(19, 0))
        assert off.resolved_close_utc("MCX", DAY) == special
        assert expiry._resolve_exchange_close_utc("MCX", DAY) == special
        sched = off.cycle_schedule(off.resolved_close_utc("MCX", DAY))
        assert sched["urgent_alert"].astimezone(IST).time() == time(18, 50)
        assert sched["auto_close"].astimezone(IST).time() == time(17, 50)
        assert sched["preclose_alert"].astimezone(IST).time() == time(17, 45)
        assert sched["cycle2_place"].astimezone(IST).time() == time(18, 35)
    # a default (dateless) row, a closed override or no row leaves the regular close
    for rows in (_special_rows(time(19, 0), on=None), _special_rows(time(19, 0), is_open=False), []):
        with patch("backend.api.helpers.exchange_clock._exchange_to_gate", return_value="MCX"), \
             patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date",
                   return_value=rows):
            assert off.resolved_close_utc("MCX", DAY) == regular


def test_consumers_use_the_special_session_aware_resolver():
    from backend.api.algo import expiry, expiry_readiness
    assert "resolved_close_utc as close_resolver" in inspect.getsource(tc.expiry_terminal_check_once)
    assert "resolved_close_utc as close_resolver" in inspect.getsource(
        expiry_readiness.expiry_release_halted_check_once)
    assert "close_time = resolved_close_utc(" in inspect.getsource(   # R12: the one helper
        expiry.ExpiryEngine._staged_hold_terms)


def test_close_hm_fails_loud_without_a_literal():
    assert off.close_hm("NFO", DAY) == (15, 30)
    with patch("backend.shared.helpers.ramboq_logger.get_logger") as gl:
        hm = off.close_hm("NOSUCH", DAY)
    assert hm == (15, 30) and gl.return_value.error.call_count == 1


# ---- ratchet: no new clock literal in the close-cycle modules ---------------

MODULES = [
    "backend/api/algo/expiry.py", "backend/api/algo/expiry_cycles.py",
    "backend/api/algo/expiry_cycle_offsets.py", "backend/api/algo/expiry_terminal_check.py",
    "backend/api/algo/expiry_readiness.py", "backend/api/algo/expiry_escalation.py",
    "backend/api/algo/expiry_scan_guard.py", "backend/api/algo/expiry_hold_policy.py",
    "backend/api/algo/expiry_operator_cancel.py", "backend/api/algo/expiry_itm_buffer.py",
    "backend/api/algo/actions_live.py", "backend/api/algo/order_hold.py",
    "backend/api/algo/order_hold_gate.py", "backend/api/algo/order_release_gate.py",
    "backend/api/algo/chase_close_pricing.py", "backend/api/algo/agent_engine_windows.py",
    "backend/api/algo/agent_engine_specs.py", "backend/api/algo/market_lifecycle.py",
    "backend/api/algo/daily_snapshot.py",
    "backend/api/algo/grammar_tokens/metric_is_expiry_preclose_alert_window.py",
    "backend/api/algo/grammar_tokens/metric_is_expiry_preclose_close_window.py",
    "backend/api/algo/grammar_tokens/metric_days_until_expiry.py",
    "backend/api/background_tasks/session_cycle.py", "backend/api/background_tasks/post_market.py",
    "backend/api/background_tasks/expiry_watch.py",
]
ALLOW = Path(__file__).with_name("expiry_clock_literals_allowlist.json")
_HHMM = re.compile(r"^(?:[01]?\d|2[0-3]):[0-5]\d$")
_MIN_NAME = re.compile(r"(LEAD|OFFSET|GRACE|DELAY).*(MIN|MINUTES)|MINUTES?$")


def _int(node, lo, hi):
    return (isinstance(node, ast.Constant) and type(node.value) is int and lo <= node.value <= hi)


def _is_hm_tuple(node) -> bool:                              # (15, 30)
    return (isinstance(node, ast.Tuple) and len(node.elts) == 2
            and _int(node.elts[0], 9, 23) and _int(node.elts[1], 0, 59))


def _call_hits(node) -> int:                                 # dtime(15, 30), hour=16
    if not isinstance(node, ast.Call):
        return 0
    name = getattr(node.func, "id", getattr(node.func, "attr", ""))
    timed = (name in ("time", "dtime", "_dtime", "_time", "_t") and len(node.args) >= 2
             and _int(node.args[0], 0, 23) and _int(node.args[1], 0, 59))
    return int(timed) + sum(1 for k in node.keywords if k.arg == "hour" and _int(k.value, 0, 23))


def _is_hhmm_string(node, docstrings) -> bool:               # "23:30"
    return (isinstance(node, ast.Constant) and isinstance(node.value, str)
            and id(node) not in docstrings and bool(_HHMM.match(node.value)))


def _minute_constant_hits(node) -> int:                      # ALERT_LEAD_MINUTES = 65
    if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
            and type(node.value.value) in (int, float)):
        return 0
    return sum(1 for t in node.targets
               if isinstance(t, ast.Name) and t.id.isupper() and _MIN_NAME.search(t.id))


def _docstring_ids(tree) -> set:
    owners = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    return {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, owners) and n.body and isinstance(n.body[0], ast.Expr)}


def count_clock_literals(src: str) -> int:
    tree = ast.parse(src)
    docs = _docstring_ids(tree)
    return sum(int(_is_hm_tuple(n)) + _call_hits(n) + int(_is_hhmm_string(n, docs))
               + _minute_constant_hits(n) for n in ast.walk(tree))


def current_counts() -> dict:
    out = {}
    for rel in MODULES:
        c = count_clock_literals((ROOT / rel).read_text())
        if c:
            out[rel] = c
    return out


if os.environ.get("UPDATE_EXPIRY_CLOCK_ALLOWLIST") == "1":
    old = json.loads(ALLOW.read_text()) if ALLOW.exists() else None
    cur = current_counts()
    new = cur if old is None else {k: min(v, old[k]) for k, v in cur.items() if k in old}
    ALLOW.write_text(json.dumps(new, indent=2, sort_keys=True) + "\n")


def test_no_new_clock_literal_in_close_cycle_modules():
    allow = json.loads(ALLOW.read_text())
    bad = {k: f"{v} > {allow.get(k, 0)}" for k, v in current_counts().items() if v > allow.get(k, 0)}
    assert not bad, ("new clock literal in a close-cycle module; use an offset in "
                     f"expiry_cycle_offsets.py from the resolved close: {bad}")


def test_every_listed_module_exists():
    assert all((ROOT / rel).exists() for rel in MODULES)


def test_counter_catches_each_shape_and_ignores_docs():
    src = ('"""doc 23:30 (15, 30)"""\n'
           'A = (15, 30)\nB = dtime(23, 55)\nC = now.replace(hour=16, minute=0)\n'
           'D = cfg.get("end", "23:30")\nALERT_LEAD_MINUTES = 65\n'
           'E = (10, 0.25)\nF = (0, 0)\n# (15, 30)\nG = OFFSETS["x"][0]\n')
    assert count_clock_literals(src) == 5


def test_the_removed_literals_stay_removed():
    for rel in ("backend/api/algo/grammar_tokens/metric_is_expiry_preclose_alert_window.py",
                "backend/api/algo/grammar_tokens/metric_is_expiry_preclose_close_window.py",
                "backend/api/algo/grammar_tokens/metric_days_until_expiry.py",
                "backend/api/algo/expiry_cycles.py", "backend/api/algo/expiry_terminal_check.py",
                "backend/api/algo/expiry_readiness.py"):
        assert count_clock_literals((ROOT / rel).read_text()) == 0, rel
