"""#44: exchange lists come from backend/shared/exchanges.py; an exchange missing from any
generated list fails here."""
import inspect

from backend.shared import exchanges as ex


def test_not_found_symbol_loads_no_bcd_nco_dump():
    """Operator decision (OOM history): the historical all-exchange search never walks BCD/NCO,
    so a symbol found nowhere triggers no extra instrument dump."""
    assert ex.INSTRUMENT_SEARCH_EXCHANGES == ("NFO", "BFO", "NSE", "BSE", "MCX", "CDS")
    assert not {"BCD", "NCO"} & set(ex.INSTRUMENT_SEARCH_EXCHANGES)
    assert set(ex.INSTRUMENT_SEARCH_EXCHANGES) <= set(ex.ALL_EXCHANGES)


def test_historical_search_arms_use_the_registry(monkeypatch):
    from backend.api.routes import options_helpers
    assert options_helpers.INSTRUMENT_SEARCH_EXCHANGES is ex.INSTRUMENT_SEARCH_EXCHANGES
    src = inspect.getsource(options_helpers)
    assert '"NFO", "BFO", "NSE", "BSE", "MCX", "CDS"' not in src


def test_backfill_fo_set_is_registry_fo_set():
    from backend.brokers import broker_apis_backfill as b
    src = inspect.getsource(b)
    assert "set(FO_EXCHANGES)" in src and {"BCD", "NCO"} <= set(ex.FO_EXCHANGES)


def test_market_status_cold_fallback_is_registry_segments(monkeypatch):
    from backend.api.background_tasks import market_status as ms
    from backend.api.helpers import exchange_clock
    monkeypatch.setattr(exchange_clock, "get_sessions_for_gate", lambda *a, **k: [], raising=False)
    src = inspect.getsource(ms)
    assert "exchanges_for_segment('equity')" in src and "exchanges_for_segment('commodity')" in src
    assert "{'NSE', 'BSE', 'NFO', 'BFO', 'CDS'}" not in src


def test_exchange_clock_seed_rows_cover_registry_segments():
    from backend.api.helpers import exchange_clock as ec
    rows = {r["gate"]: r["exchanges"] for r in ec._SEED_ROWS}
    assert set(rows["NON-MCX"]) == set(ex.exchanges_for_segment("equity")) and "BCD" in rows["NON-MCX"]
    assert set(rows["MCX"]) == set(ex.exchanges_for_segment("commodity")) and "NCO" in rows["MCX"]


def test_every_exchange_in_exactly_one_segment_list():
    eq, co = set(ex.exchanges_for_segment("equity")), set(ex.exchanges_for_segment("commodity"))
    assert eq | co == set(ex.ALL_EXCHANGES) and not (eq & co)


def test_intraday_close_class_matches_old_literal():
    from backend.api.persistence import intraday_store as st
    src = inspect.getsource(st)
    assert 'exch in ("NSE", "NFO", "BSE", "BFO")' not in src
    for code, group in (("NSE", "equity"), ("NFO", "derivatives"), ("BSE", "equity"), ("BFO", "derivatives")):
        assert ex.segment_for_exchange(code) == "equity" and ex.hours_group_for_exchange(code) == group
    for code in ("CDS", "BCD"):
        assert ex.hours_group_for_exchange(code) == "currency"
