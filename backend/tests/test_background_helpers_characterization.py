"""Behavioural characterization of pure / near-pure helpers in
``backend.api.background``.

Written against the pre-split single-file module and kept green after the
split into ``backend/api/background_tasks/*`` -- every assertion goes through
the ``backend.api.background`` facade, so the tests are independent of which
module a body lives in. Covers helpers that the older suite left thin.
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest

import backend.api.background as bg


# ── _html_inr ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("val,expected", [
    (None, "—"),
    (0, "₹0"),
    (999.4, "₹999"),
    (12345.6, "₹12,346"),
    (-12345.6, "-₹12,346"),
    (100000, "₹1.00 L"),
    (-250000, "-₹2.50 L"),
    (10000000, "₹1.00 Cr"),
    (-25000000, "-₹2.50 Cr"),
])
def test_html_inr(val, expected):
    assert bg._html_inr(val) == expected


# ── _bg_parse_expiry_check_time ──────────────────────────────────────────
@pytest.mark.parametrize("raw,expected", [
    ("09:20", (9, 20)),
    ("0:5", (0, 5)),
    ("23:59", (23, 59)),
    ("24:00", (9, 20)),
    ("10:60", (9, 20)),
    ("garbage", (9, 20)),
    ("", (9, 20)),
    ("a:b", (9, 20)),
])
def test_parse_expiry_check_time(raw, expected):
    assert bg._bg_parse_expiry_check_time(raw) == expected


def test_parse_expiry_check_time_none_falls_back():
    assert bg._bg_parse_expiry_check_time(None) == (9, 20)  # type: ignore[arg-type]


# ── _bg_extract_ltp_from_resp ────────────────────────────────────────────
def test_extract_ltp_from_resp_branches():
    resp = {
        "NSE:NIFTY 50": {"last_price": 24500.5},
        "NSE:BANK": {"last_price": "51000"},
        "NSE:BAD": {"last_price": "x"},
        "NSE:NONE": {"last_price": None},
        "NSE:EMPTY": None,
    }
    under = {
        "NIFTY": "NSE:NIFTY 50", "BANKNIFTY": "NSE:BANK", "BAD": "NSE:BAD",
        "NONE": "NSE:NONE", "EMPTY": "NSE:EMPTY", "MISSING": "NSE:MISSING",
    }
    assert bg._bg_extract_ltp_from_resp(under, resp) == {
        "NIFTY": 24500.5, "BANKNIFTY": 51000.0,
    }


def test_extract_ltp_from_resp_empty():
    assert bg._bg_extract_ltp_from_resp({}, {"x": {"last_price": 1}}) == {}


# ── _bg_total_field / _perf_extract_total_pnl_fields ─────────────────────
def test_bg_total_field_branches():
    assert bg._bg_total_field(pd.DataFrame(), "pnl") == 0.0
    assert bg._bg_total_field(pd.DataFrame(), "pnl", default=7.0) == 7.0
    frame = pd.DataFrame([{"pnl": 12.5, "x": None}])
    assert bg._bg_total_field(frame, "pnl") == 12.5
    assert bg._bg_total_field(frame, "missing", default=3.0) == 3.0
    assert bg._bg_total_field(frame, "x", default=4.0) == 4.0


def test_perf_extract_total_pnl_fields_p_day_falls_back_to_p_pnl():
    h = pd.DataFrame([
        {"account": "A", "pnl": 1.0, "day_change_val": 2.0},
        {"account": "TOTAL", "pnl": 10.0, "day_change_val": 3.0},
    ])
    p_no_day = pd.DataFrame([{"account": "TOTAL", "pnl": 40.0}])
    assert bg._perf_extract_total_pnl_fields(h, p_no_day) == (3.0, 10.0, 40.0, 40.0)
    p_day = pd.DataFrame([{"account": "TOTAL", "pnl": 40.0, "day_change_val": 5.0}])
    assert bg._perf_extract_total_pnl_fields(h, p_day) == (3.0, 10.0, 40.0, 5.0)
    empty = pd.DataFrame(columns=["account", "pnl", "day_change_val"])
    assert bg._perf_extract_total_pnl_fields(empty, empty) == (0.0, 0.0, 0.0, 0.0)


# ── pnl-sync date helpers ────────────────────────────────────────────────
def test_weekdays_after_half_open_span():
    mon = date(2026, 12, 14)
    assert bg._weekdays_after(mon, mon) == 0
    assert bg._weekdays_after(mon, date(2026, 12, 15)) == 1
    assert bg._weekdays_after(mon, date(2026, 12, 18)) == 4   # Tue..Fri
    assert bg._weekdays_after(date(2026, 12, 18), date(2026, 12, 21)) == 1  # Sat, Sun skipped, Mon counts
    assert bg._weekdays_after(date(2026, 12, 21), mon) == 0   # b < a


def test_pnl_sync_needs_resume_predicate():
    today = date(2026, 12, 18)
    now = datetime(2026, 12, 18, 6, 0)
    target = dtime(5, 30)
    yday = today - timedelta(days=1)
    assert bg._pnl_sync_needs_resume(now, today, yday, target) is True
    # absent cycle marker never resumes
    assert bg._pnl_sync_needs_resume(now, today, None, target) is False
    # cycle already finished today
    assert bg._pnl_sync_needs_resume(now, today, today, target) is False
    # wake-up has not run today
    assert bg._pnl_sync_needs_resume(now, yday, yday, target) is False
    # before the wake-up time
    assert bg._pnl_sync_needs_resume(datetime(2026, 12, 18, 5, 0), today, yday, target) is False


# ── holiday refresh catch-up ─────────────────────────────────────────────
def test_hr_needs_catchup():
    now = datetime(2026, 12, 18, 6, 0)
    t = dtime(5, 30)
    assert bg._hr_needs_catchup(now, None, t) is True
    assert bg._hr_needs_catchup(now, date(2026, 12, 17), t) is True
    assert bg._hr_needs_catchup(now, date(2026, 12, 18), t) is False
    assert bg._hr_needs_catchup(datetime(2026, 12, 18, 5, 0), None, t) is False


# ── deploy sync decision ─────────────────────────────────────────────────
def test_deploy_sync_decision_full_state_machine():
    t0 = datetime(2026, 12, 18, 10, 0)
    st: dict = {}
    # git failure: carried forward unchanged
    keep = {"diverged_since": t0, "diverged_pair": ("a", "b"), "alerted_pair": None}
    alert, new = bg._deploy_sync_decision(None, "b", t0, keep)
    assert alert is False and new == keep and new is not keep
    # match: recovered / cleared
    alert, new = bg._deploy_sync_decision("a", "a", t0, keep)
    assert alert is False and new == {"diverged_since": None, "diverged_pair": None, "alerted_pair": None}
    # first divergence starts the clock, no alert
    alert, st = bg._deploy_sync_decision("a", "b", t0, {})
    assert alert is False and st["diverged_since"] == t0 and st["diverged_pair"] == ("a", "b")
    # within grace
    alert, st = bg._deploy_sync_decision("a", "b", t0 + timedelta(seconds=60), st, grace_seconds=600)
    assert alert is False and st["alerted_pair"] is None
    # past grace -> alert once
    alert, st = bg._deploy_sync_decision("a", "b", t0 + timedelta(seconds=601), st, grace_seconds=600)
    assert alert is True and st["alerted_pair"] == ("a", "b")
    # suppressed afterwards
    alert, st2 = bg._deploy_sync_decision("a", "b", t0 + timedelta(seconds=1200), st, grace_seconds=600)
    assert alert is False and st2["alerted_pair"] == ("a", "b")
    # remote moved again: fresh clock
    alert, st3 = bg._deploy_sync_decision("a", "c", t0 + timedelta(seconds=1300), st2, grace_seconds=600)
    assert alert is False and st3["diverged_pair"] == ("a", "c") and st3["alerted_pair"] is None


# ── watchdog helpers ─────────────────────────────────────────────────────
def _broker(acct, key="k", tok="t", attr="_conn", tok_attr="_access_token"):
    kc = SimpleNamespace(api_key=key)
    if tok is not None:
        setattr(kc, tok_attr, tok)
    return SimpleNamespace(account=acct, **{attr: kc})


def test_watchdog_select_failover_skips_current_cooloff_and_unusable():
    ticker = MagicMock()
    ticker.is_account_in_failover_cooloff.side_effect = lambda a, s: a == "COOL"
    eligible = [
        _broker("CUR"), _broker("COOL"), _broker(""),
        _broker("NOKEY", key=None), _broker("NOTOK", tok=None),
        _broker("GOOD", key="K2", tok="T2"),
    ]
    assert bg._watchdog_select_failover(eligible, "CUR", ticker, 30.0) == ("GOOD", "K2", "T2")
    assert bg._watchdog_select_failover(eligible[:5], "CUR", ticker, 30.0) is None
    # falls back to `.kite` and `.access_token`
    alt = _broker("ALT", key="K3", tok="T3", attr="kite", tok_attr="access_token")
    assert bg._watchdog_select_failover([alt], None, ticker, 30.0) == ("ALT", "K3", "T3")


def test_bg_build_degraded_msg_variants():
    ticker = MagicMock()
    ticker.seconds_since_disconnect.return_value = 125.4
    eligible = [SimpleNamespace(account="AB1234"), SimpleNamespace(account="")]
    msg = bg._bg_build_degraded_msg(ticker, eligible, "AB1234", False)
    assert msg.startswith("Degraded: both Kite accounts")
    assert "Disconnected for: 125s" in msg
    assert "AB1234" not in msg  # accounts are always masked
    re_msg = bg._bg_build_degraded_msg(ticker, [], None, True)
    assert "Degraded (re-alert)" in re_msg and "? → ?" in re_msg


# ── nav target clamp ─────────────────────────────────────────────────────
def test_nav_resolve_clamped_target(monkeypatch):
    import backend.api.helpers.exchange_clock as ec
    times = {"mcx": dtime(23, 45), "non": dtime(15, 45)}
    offs = {"mcx": 0, "non": 0}
    monkeypatch.setattr(ec, "_effective_snapshot_time", lambda r: times[r] if r in times else None)
    monkeypatch.setattr(ec, "_effective_snapshot_day_offset", lambda r: offs[r])
    assert bg._nav_resolve_clamped_target(["mcx"], ["non"]) == dtime(23, 45)
    offs["mcx"] = 1
    assert bg._nav_resolve_clamped_target(["mcx"], ["non"]) == dtime(23, 59)
    offs["mcx"] = 0
    assert bg._nav_resolve_clamped_target([], ["non"]) == dtime(15, 45)
    offs["non"] = 1
    assert bg._nav_resolve_clamped_target([], ["non"]) == dtime(23, 59)
    assert bg._nav_resolve_clamped_target([], []) == dtime(16, 0)


# ── sparkline universe collectors ────────────────────────────────────────
def _rows(*pairs):
    return SimpleNamespace(rows=[SimpleNamespace(tradingsymbol=s, exchange=e) for s, e in pairs])


def test_sparkline_collect_holdings_cached_dedups_and_defaults_exchange():
    seen: set = set()
    pairs: list = []
    cache = {"holdings": _rows(("infy", "nse"), ("INFY", "NSE"), ("tcs", None), ("", "NSE"))}
    bg._sparkline_collect_holdings_cached(seen, pairs, lambda k: cache.get(k))
    assert pairs == [("INFY", "NSE"), ("TCS", "NSE")]
    # cache miss -> nothing added, no raise
    bg._sparkline_collect_holdings_cached(seen, pairs, lambda k: None)
    assert pairs == [("INFY", "NSE"), ("TCS", "NSE")]
    # collector failure is swallowed
    def boom(_k):
        raise RuntimeError("x")
    bg._sparkline_collect_holdings_cached(seen, pairs, boom)


def test_sparkline_collect_positions_cached_default_nfo():
    seen: set = set()
    pairs: list = []
    cache = {"positions": _rows(("nifty25dec24000ce", None), ("GOLDM", "MCX"))}
    bg._sparkline_collect_positions(seen, pairs, lambda k: cache.get(k))
    assert pairs == [("NIFTY25DEC24000CE", "NFO"), ("GOLDM", "MCX")]


def test_sparkline_collect_positions_live_fallback(monkeypatch):
    from backend.brokers import broker_apis
    df = pd.DataFrame({"tradingsymbol": ["abc", "", "ABC"], "exchange": ["nfo", "NFO", "NFO"]})
    monkeypatch.setattr(broker_apis, "fetch_positions", lambda: [df])
    seen: set = set()
    pairs: list = []
    bg._sparkline_collect_positions(seen, pairs, lambda k: None)
    assert pairs == [("ABC", "NFO")]


def test_sparkline_collect_holdings_live_fallback(monkeypatch):
    from backend.brokers import broker_apis
    df = pd.DataFrame({"tradingsymbol": ["abc", "def"]})  # no exchange column -> NSE
    monkeypatch.setattr(broker_apis, "fetch_holdings", lambda: [df])
    seen: set = set()
    pairs: list = []
    bg._sparkline_collect_holdings_live(seen, pairs)
    assert pairs == [("ABC", "NSE"), ("DEF", "NSE")]
    monkeypatch.setattr(broker_apis, "fetch_holdings", lambda: [])
    bg._sparkline_collect_holdings_live(seen, pairs)
    assert len(pairs) == 2


def test_sparkline_collect_movers(monkeypatch):
    import backend.shared.helpers.mover_universe as mu
    monkeypatch.setattr(mu, "mover_warm_pairs", lambda: [("A", "NSE"), ("B", "NSE")])
    seen = {("A", "NSE")}
    pairs: list = []
    bg._sparkline_collect_movers(seen, pairs)
    assert pairs == [("B", "NSE")]


@pytest.mark.asyncio
async def test_sparkline_collect_snapshot(monkeypatch):
    async def fake(days=7):
        return [("X", "NSE"), ("Y", "NFO")]
    monkeypatch.setattr(bg, "_snapshot_book_symbols", fake)
    seen = {("X", "NSE")}
    pairs: list = []
    await bg._sparkline_collect_snapshot(seen, pairs)
    assert pairs == [("Y", "NFO")]

    async def bad(days=7):
        raise RuntimeError("db down")
    monkeypatch.setattr(bg, "_snapshot_book_symbols", bad)
    await bg._sparkline_collect_snapshot(seen, pairs)  # swallowed
    assert pairs == [("Y", "NFO")]


# ── _supervised ──────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_supervised_restarts_after_crash_and_propagates_cancel(monkeypatch):
    import asyncio
    calls = {"n": 0, "sleeps": []}

    async def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        raise asyncio.CancelledError()

    async def fake_sleep(s):
        calls["sleeps"].append(s)

    monkeypatch.setattr(bg.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await bg._supervised(flaky, name="t", restart_delay=7)
    assert calls["n"] == 2 and calls["sleeps"] == [7]
