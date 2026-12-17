"""Audit 2026-12-17 P3: default-consistency checks."""
from __future__ import annotations

import inspect
import re


def test_sim_notify_during_run_default_agrees_with_seed():
    from backend.shared.helpers.settings import SEEDS
    seed = next(r for r in SEEDS if r[1] == "simulator.notify_during_run")
    import backend.api.routes.simulator as sim
    import backend.api.algo.event_agents as ea
    for src in (inspect.getsource(sim), inspect.getsource(ea)):
        m = re.search(r'get_bool\("simulator\.notify_during_run",\s*(True|False)\)', src)
        assert m and (m.group(1) == "True") is seed[3]


def test_sparkline_snapshot_segment_uses_registry_classifier():
    import backend.api.algo.daily_snapshot as ds
    src = inspect.getsource(ds)
    assert '"equity" if exch in ("NSE", "BSE") else "derivatives"' not in src
    assert '"segment":      kite_seg_from_exchange(exch)' in src
    assert ds.kite_seg_from_exchange("MCX") == "commodity"
    assert ds.kite_seg_from_exchange("NSE") == "equity"


def test_token_walk_exchanges_single_registry_derived_source():
    from backend.shared import exchanges as X
    import backend.api.routes.quote as q
    import backend.api.persistence.instruments_store as ist
    assert X.SPARKLINE_EXCHANGES == ("NSE", "NFO", "BSE", "BFO", "MCX", "CDS")
    assert set(X.SPARKLINE_EXCHANGES) <= set(X.ALL_EXCHANGES)
    assert not {"NCO", "BCD"} & set(X.SPARKLINE_EXCHANGES)
    assert q._SPARKLINE_EXCHANGES is X.SPARKLINE_EXCHANGES
    assert ist._SPARKLINE_EXCHANGES is X.SPARKLINE_EXCHANGES


def test_token_lookup_order_and_stores_use_it():
    from backend.shared.exchanges import token_lookup_order
    assert token_lookup_order("MCX")[0] == "MCX"
    assert token_lookup_order("MCX").count("MCX") == 1
    assert token_lookup_order(None) == ["NSE", "NFO", "BSE", "BFO", "MCX", "CDS"]
    from backend.api.persistence.ohlcv_store import _find_ohlcv_token
    from backend.api.persistence.intraday_store import _find_intraday_token
    tm = {("X", "BSE"): 7, ("X", "NSE"): 5}
    assert _find_ohlcv_token(tm, "X", "BSE") == 7
    assert _find_ohlcv_token(tm, "X", "MCX") == 5   # walk order NSE before BSE
    assert _find_intraday_token(tm, "X", "BSE") == 7
    assert _find_intraday_token(tm, "Y", "NSE") is None


def test_exchange_walk_order_registry_derived_and_complete():
    from backend.api.routes.quote import _exchange_walk_order
    for e in ("NSE", "BSE", "NFO", "MCX", "NCO", "CDS"):
        w = _exchange_walk_order(e)
        assert w[0] in (e, "MCX") and len(w) == len(set(w))
        assert e in w
    assert _exchange_walk_order("NSE")[:2] == ["NSE", "BSE"]
    assert _exchange_walk_order("NCO")[0] == "MCX"


def test_expiry_auto_close_default_exchanges_from_expiry_engine():
    from backend.api.algo.expiry import EXPIRY_ROUTED_EXCHANGES
    assert EXPIRY_ROUTED_EXCHANGES == ("NFO", "MCX")
    import backend.api.algo.actions_sim as s, backend.api.algo.actions_paper as p
    for m in (s, p):
        assert "EXPIRY_ROUTED_EXCHANGES" in inspect.getsource(m)


def test_calendar_paths_use_ist_not_system_clock():
    import backend.api.routes.instruments as a
    import backend.api.persistence.backfill as b
    import backend.api.persistence.ohlcv_store as c
    import backend.api.routes.exchange_schedule as d
    import backend.api.routes.options_helpers as e
    import backend.api.background as f
    for m in (a, b, c, d, e, f):
        src = inspect.getsource(m)
        assert "date.today()" not in src, m.__name__
        assert "datetime.now()" not in src, m.__name__


def test_exchange_schedule_dto_uses_ist_today(monkeypatch):
    from datetime import date, datetime
    from types import SimpleNamespace
    import backend.api.routes.exchange_schedule as d
    from zoneinfo import ZoneInfo
    monkeypatch.setattr(d, "timestamp_indian",
                        lambda: datetime(2026, 12, 17, 0, 30, tzinfo=ZoneInfo("Asia/Kolkata")))
    # the IST date, never the (possibly UTC) system date, decides editability
    src = inspect.getsource(d._to_dto)
    assert "timestamp_indian().date()" in src


def test_date_time_utils_ist_log_line_uses_ist_date():
    import backend.shared.helpers.date_time_utils as u
    src = inspect.getsource(u)
    assert "Current Time in IST: {today_local()}" not in src
