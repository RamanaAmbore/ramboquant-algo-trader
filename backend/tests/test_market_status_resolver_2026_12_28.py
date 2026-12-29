"""#142 S2a: the resolver rule, and an edit-path x consumer matrix.

The "database" is a list read by a fake ``exchange_clock._force_refresh``; an edit
changes the list and expires the TTL, and every consumer must follow without restart.
"""
from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from backend.api.helpers import exchange_clock as ec
from backend.api.helpers import exchange_clock_holidays as ech
from backend.api.helpers import market_status_resolver as msr

IST = ZoneInfo("Asia/Kolkata")
WD = date(2026, 12, 28)   # Monday
HOL = date(2026, 12, 29)  # listed holiday
ALL_NONMCX = ["NSE", "BSE", "NFO", "BFO", "CDS"]


def _row(d, gate="NON-MCX", exchanges=ALL_NONMCX, is_open=True, open_=time(8, 0),
         close=time(15, 30), source="operator", reason=None):
    return SimpleNamespace(
        gate=gate, exchanges=list(exchanges), date=d, weekdays=None if d else [0, 1, 2, 3, 4],
        is_open=is_open, open_time=open_, close_time=close, snapshot_time=None,
        snapshot_reset_time=None, session_name="regular", source=source, reason=reason)


DEFAULTS = [_row(None, source="system"),
            _row(None, gate="MCX", exchanges=["MCX", "NCO"], close=time(23, 55), source="system")]


@pytest.fixture
def world(monkeypatch):
    """(db_rows, specials, holidays): the only I/O behind every consumer."""
    from backend.brokers import broker_apis as ba
    from backend.shared.helpers import market_probe
    db, specials, holidays = list(DEFAULTS), [], {HOL}

    async def _load():
        ec._CACHE = list(db)
        ec._cache_loaded_at = __import__("time").monotonic()

    monkeypatch.setattr(ec, "_CACHE", [])
    monkeypatch.setattr(ec, "_cache_loaded_at", 0.0)
    monkeypatch.setattr(ec, "_force_refresh", _load)
    monkeypatch.setattr(ech, "_HOLIDAYS", {"NSE": frozenset(holidays), "MCX_FULL": frozenset()})
    monkeypatch.setattr(ba, "fetch_holidays", lambda e="NSE": set(holidays))
    monkeypatch.setattr(ba, "fetch_special_sessions", lambda e="NSE": list(specials))
    monkeypatch.setattr(ba, "fetch_special_sessions_async", AsyncMock(side_effect=lambda e="NSE": list(specials)))
    monkeypatch.setattr(ba, "_read_special_sessions_async", AsyncMock(side_effect=lambda e, d: list(specials)))
    monkeypatch.setattr(market_probe, "probe_market_active", lambda e: True)
    return db, specials, holidays


def _at(d, h, m=0):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)


async def _answers(now, exchange="NSE") -> dict:
    """Every consumer's answer for *exchange* at *now*."""
    from backend.api.algo import market_cycle_calendar as cal
    from backend.api.algo.agent_engine import (
        _build_context, _prewarm_special_sessions_for_exchange, _symbol_exchange_open)
    from backend.api.algo.market_lifecycle import _enumerate_exchanges, _exchange_is_open
    from backend.api.background_tasks import market_status as ms
    from backend.shared.helpers.date_time_utils import _segment_is_open
    from backend.shared.helpers.utils import config

    await _prewarm_special_sessions_for_exchange(exchange)  # refreshes on TTL expiry
    entry = _enumerate_exchanges(today=now.date())["nse"]
    return {
        "order_gate": _symbol_exchange_open(exchange, _build_context(now)),
        "status": _segment_is_open(config["market_segments"]["equity"], now),
        "lifecycle": _exchange_is_open(entry, now),
        "poller": ms.is_segment_open_cached(exchange, now),
        "market_day": await cal.market_day(now.date(), exchange) == cal.OPEN,
    }


def _edit(db, row):
    db.append(row)
    ec._cache_loaded_at = 0.0  # TTL elapsed


async def test_closed_override_reaches_every_consumer_without_restart(world):
    db = world[0]
    now = _at(WD, 11)
    before = await _answers(now)
    assert before["order_gate"] and before["status"] and before["lifecycle"] and before["market_day"]
    _edit(db, _row(WD, is_open=False))  # times set: is_open=False is still honoured
    assert await _answers(now) == dict.fromkeys(before, False)
    from unittest.mock import patch
    with patch.object(ec, "_now_ist", return_value=now):
        assert not ec.is_exchange_open("NSE") and not ec.is_any_segment_open(["NSE"])


async def test_open_override_on_a_holiday_reaches_every_consumer(world):
    db = world[0]
    now = _at(HOL, 11)
    before = await _answers(now)
    assert not before["order_gate"] and not before["status"] and not before["market_day"]
    _edit(db, _row(HOL))
    assert await _answers(now) == dict.fromkeys(before, True)


@pytest.mark.parametrize("hhmm,want", [((8, 0), False), ((9, 14), False), ((9, 15), True),
                                        ((15, 29), True), ((15, 30), False)])
async def test_open_override_never_widens_order_hours_to_connectivity(world, hhmm, want):
    _edit(world[0], _row(HOL))  # open_time 08:00
    got = await _answers(_at(HOL, *hhmm))
    assert got["order_gate"] is want and got["status"] is want and got["lifecycle"] is want


async def test_date_row_closes_the_exchanges_it_does_not_list(world):
    from backend.api.algo.agent_engine import _build_context, _symbol_exchange_open
    _edit(world[0], _row(HOL, exchanges=["NSE", "BSE"]))
    await ec.refresh()
    ctx = _build_context(_at(HOL, 11))
    assert _symbol_exchange_open("NSE", ctx)
    assert not _symbol_exchange_open("NFO", ctx)
    assert _symbol_exchange_open("MCX", ctx) is ctx["mcx_open"]  # other gate untouched


async def test_closed_override_beats_special_session_and_extra_day(world, monkeypatch):
    from backend.shared.helpers import date_time_utils as dtu
    db, specials, _ = world
    specials.append({"date": WD, "start": time(9, 15), "end": time(15, 30)})
    monkeypatch.setattr(dtu, "_parse_extra_trading_days", lambda: {WD})
    _edit(db, _row(WD, is_open=False, open_=None, close=None))
    got = await _answers(_at(WD, 11))
    assert not any(got[k] for k in ("order_gate", "status", "lifecycle", "market_day"))


async def test_extra_trading_day_opens_a_holiday(world, monkeypatch):
    from backend.shared.helpers import date_time_utils as dtu
    monkeypatch.setattr(dtu, "_parse_extra_trading_days", lambda: {HOL})
    got = await _answers(_at(HOL, 11))
    assert got["order_gate"] and got["status"] and got["lifecycle"] and got["market_day"]


async def test_today_pin_is_not_an_override(world):
    _edit(world[0], _row(HOL, source="system", reason="pinned: a shortened close"))
    assert not (await _answers(_at(HOL, 11)))["order_gate"]


async def test_unloaded_schedule_blocks_orders_after_an_attempt(world, monkeypatch):
    from backend.api.algo.agent_engine import _build_context, _symbol_exchange_open
    now = _at(WD, 11)
    assert _symbol_exchange_open("NSE", _build_context(now))  # never attempted
    monkeypatch.setattr(ec, "_load_attempted", True)
    ctx = _build_context(now)
    assert ctx["nse_open"] and not _symbol_exchange_open("NSE", ctx)


async def test_sessions_follow_the_override(world):
    from backend.api.helpers.market_status_sessions import today_session_windows
    now = _at(HOL, 11)
    _edit(world[0], _row(HOL, close=time(14, 0)))
    await ec.refresh()
    nse = (await today_session_windows(now))["nse"]
    assert (nse["open"], nse["close"]) == ("09:15", "14:00")


def test_resolve_reports_source_and_hours(world):
    cfg = {"holiday_exchange": "NSE", "sessions": [{"start": "09:15", "end": "15:30"}]}
    kw = dict(holidays={HOL}, special=[])
    got = msr.resolve(WD, "NSE", cfg, **kw)
    assert (got.state, got.open_time, got.close_time, got.source) == (
        "open", time(9, 15), time(15, 30), "default")
    assert msr.resolve(HOL, "NSE", cfg, **kw).source == "holiday"
    assert msr.resolve(HOL, "NSE", cfg, **kw).state == "closed"
    special = [{"date": HOL, "start": time(18), "end": time(19)}]
    assert msr.resolve(HOL, "NSE", cfg, holidays={HOL}, special=special).source == "special_session"
    ec._CACHE = [_row(HOL)]
    assert msr.resolve(HOL, "NSE", cfg, **kw).source == "schedule"


@pytest.mark.parametrize("exchange,gate,key", [
    ("MCX", "MCX", "commodity"), ("CDS", "CURRENCY", "currency_hours")])
@pytest.mark.parametrize("day,is_open", [(WD, False), (date(2027, 1, 2), True)])
async def test_mcx_and_currency_overrides(world, exchange, gate, key, day, is_open):
    from backend.api.algo.agent_engine import _build_context, _symbol_exchange_open
    from backend.api.routes.quote import _is_exchange_segment_closed
    from backend.shared.helpers import date_time_utils as dtu
    from backend.shared.helpers.utils import config
    from unittest.mock import patch
    cfg = config[key] if key in config else config["market_segments"][key]
    now = _at(day, 11)
    _edit(world[0], _row(day, gate=gate, exchanges=[exchange], is_open=is_open, close=time(17, 0)))
    await ec.refresh()
    assert _symbol_exchange_open(exchange, _build_context(now)) is is_open
    assert dtu._segment_is_open(cfg, now) is is_open
    with patch.object(dtu, "timestamp_indian", return_value=now):
        assert _is_exchange_segment_closed(exchange) is (not is_open)


async def test_closed_equity_row_also_closes_the_currency_exchanges_it_lists(world):
    from backend.api.algo.agent_engine import _build_context, _symbol_exchange_open
    _edit(world[0], _row(WD, is_open=False))
    await ec.refresh()
    assert not _symbol_exchange_open("CDS", _build_context(_at(WD, 11)))


async def test_open_override_reaches_perf_probe_watchdog_and_pre_open_pin(world, monkeypatch):
    from backend.api.background_tasks import perf_refresh, ticker_watchdog
    from backend.api.helpers import snapshot_gate
    from backend.shared.helpers.utils import config
    day = date(2027, 1, 2)  # Saturday
    seg = [{"holiday_exchange": "NSE", "exchanges": set(ALL_NONMCX),
            "hours_start": time(8, 0), "hours_end": time(15, 30)}]
    probe = lambda: perf_refresh._perf_probe_open_segments(seg, {}, _at(day, 11))
    monkeypatch.setattr(ticker_watchdog, "_get_segments", lambda: seg)
    monkeypatch.setattr(ticker_watchdog, "timestamp_indian", lambda: _at(day, 11))
    from backend.shared.helpers import market_probe
    monkeypatch.setattr(market_probe, "probe_market_active", lambda e: False)
    watch = lambda: ticker_watchdog._watchdog_check_market_open({}, [day.year], lambda e: set())
    assert await probe() == [] and not await watch()
    _edit(world[0], _row(day, open_=time(10, 0)))
    await ec.refresh()
    assert await probe() == seg and await watch()
    assert snapshot_gate._segment_today_open_time(
        config["market_segments"]["equity"], _at(day, 9)) == time(10, 0)


def test_resolve_agrees_with_the_consumers_over_the_characterisation_matrix(world, monkeypatch):
    from backend.shared.helpers import date_time_utils as dtu, market_probe
    from backend.tests import test_market_status_characterisation_2026_12_28 as ch
    monkeypatch.setattr(market_probe, "probe_market_active", lambda e: False)
    from backend.brokers import broker_apis as ba
    monkeypatch.setattr(ba, "fetch_holidays", lambda e="NSE": {ch.HOL})
    monkeypatch.setattr(ba, "fetch_special_sessions", lambda e="NSE": ch.SPEC_ROWS)
    codes = {"eq": "NSE", "mcx": "MCX", "cds": "CDS"}
    for seg, d, hhmm, _want in ch.MATRIX:
        now = ch._at(d, hhmm)
        got = msr.resolve(d, codes[seg], ch.CFG[seg], holidays={ch.HOL}, special=ch.SPEC_ROWS)
        assert got.open_at(now.time()) is dtu._segment_is_open(ch.CFG[seg], now), (seg, d, hhmm)


# ── #142 S2b: snapshot clock, close time, NSE open, pollers, ticker, messages ──

def _clock(now):
    from unittest.mock import patch
    return patch.object(ec, "_now_ist", return_value=now)


@pytest.mark.parametrize("exchange", ["NSE", "NFO", "CDS"])
async def test_snapshot_clock_follows_closed_open_and_removed_rows(world, exchange):
    db = world[0]
    await ec.refresh()
    with _clock(_at(WD, 11)):
        assert ec.is_exchange_open(exchange) and ec.is_any_segment_open([exchange])
        row = _row(WD, is_open=False)  # times set
        _edit(db, row)
        await ec.refresh()
        assert not ec.is_exchange_open(exchange) and not ec.is_any_segment_open([exchange])
        db.remove(row)
        ec._cache_loaded_at = 0.0
        await ec.refresh()
        assert ec.is_exchange_open(exchange)


@pytest.mark.parametrize("kind", ["special", "extra"])
async def test_snapshot_clock_follows_level_two_on_a_holiday(world, monkeypatch, kind):
    from backend.shared.helpers import date_time_utils as dtu
    _db, specials, _h = world
    await ec.refresh()
    now = _at(HOL, 11)
    with _clock(now):
        assert not ec.is_exchange_open("NSE") and not ec.is_any_segment_open(["NSE"])
        assert ec.get_today_gate_sessions("NON-MCX") == []
        if kind == "special":
            specials.append({"date": HOL, "start": time(10, 30), "end": time(11, 30)})
        else:
            monkeypatch.setattr(dtu, "_parse_extra_trading_days", lambda: {HOL})
        assert ec.is_exchange_open("NSE") and ec.is_any_segment_open(["NSE"])
        rows = ec.get_today_gate_sessions("NON-MCX")
        assert rows[0].open_time == (time(10, 30) if kind == "special" else time(8, 0))
    _edit(world[0], _row(HOL, is_open=False))  # a closing date row still wins
    await ec.refresh()
    with _clock(now):
        assert not ec.is_exchange_open("NSE")
        assert ec.get_today_gate_sessions("NON-MCX") == []


async def test_dated_currency_row_close_beats_currency_hours(world):
    _edit(world[0], _row(WD, gate="CURRENCY", exchanges=["CDS"], close=time(12, 0)))
    await ec.refresh()
    with _clock(_at(WD, 13)):
        assert not ec.is_exchange_open("CDS")


@pytest.mark.parametrize("exchange,gate", [("NFO", "NON-MCX"), ("MCX", "MCX")])
async def test_close_time_follows_same_day_edit_past_its_cache(world, exchange, gate):
    from backend.shared.helpers.date_time_utils import close_time_for_exchange
    await ec.refresh()
    before = close_time_for_exchange(exchange, WD)  # warms the per-day cache
    row = _row(WD, gate=gate, exchanges=[exchange], close=time(13, 0))
    _edit(world[0], row)
    await ec.refresh()
    assert close_time_for_exchange(exchange, WD) == (13, 0)
    row.is_open = False  # closed: callers still get the default close
    assert close_time_for_exchange(exchange, WD) == before
    world[0].remove(row)
    ec._cache_loaded_at = 0.0
    await ec.refresh()
    assert close_time_for_exchange(exchange, WD) == before
    world[1].append({"date": WD, "start": time(18), "end": time(19, 15)})
    assert close_time_for_exchange(exchange, WD) == (19, 15)


async def test_nse_open_time_follows_same_day_edit(world):
    await ec.refresh()
    with _clock(_at(WD, 7)):
        assert ec.get_nse_open_time() == time(8, 0)
        _edit(world[0], _row(WD, is_open=False))
        await ec.refresh()
        assert ec.get_nse_open_time() is None and ec._is_market_day_today()  # MCX still trades
        _edit(world[0], _row(WD, gate="MCX", exchanges=["MCX"], is_open=False))
        await ec.refresh()
        assert not ec._is_market_day_today()


async def test_prev_close_cutoff_unchanged_by_edits(world):
    with _clock(_at(WD, 11)):
        before = await ec.settlement_cutoff_for("NON-MCX")
        _edit(world[0], _row(WD, is_open=False))
        world[1].append({"date": WD, "start": time(18), "end": time(19)})
        await ec.refresh()
        assert await ec.settlement_cutoff_for("NON-MCX") == before


@pytest.mark.parametrize("closed", [["NON-MCX"], ["NON-MCX", "MCX"]])
async def test_poller_cache_follows_closed_gates(world, monkeypatch, closed):
    from backend.api.background_tasks import market_status as ms
    now = _at(WD, 11)
    monkeypatch.setattr(ms, "timestamp_indian", lambda: now)
    monkeypatch.setattr(ms, "_msc_marker_date", AsyncMock(return_value=WD))
    with _clock(now):
        await ms._resolve_market_status_today(force=True)
        assert ms.is_segment_open_cached("NON-MCX", now) and ms.is_segment_open_cached("NSE", now)
        _edit(world[0], _row(WD, is_open=False))
        if "MCX" in closed:
            _edit(world[0], _row(WD, gate="MCX", exchanges=["MCX", "NCO"], is_open=False))
        await ec.refresh()
        assert not ms.is_segment_open_cached("NON-MCX", now)
        assert not ms.is_segment_open_cached("NSE", now)
        assert ms.is_any_segment_open_cached(now) is (len(closed) == 1)


@pytest.mark.parametrize("edit,verdict", [("closed", "closed"), ("open", "open"), ("extra", "open")])
async def test_ticker_calendar_and_draft_sweep_follow_edits(world, monkeypatch, edit, verdict):
    from backend.api.background_tasks import session_cycle as sc
    from backend.shared.helpers import date_time_utils as dtu
    day = WD if edit == "closed" else date(2027, 1, 2)
    await ec.refresh()
    before = await sc._ticker_calendar_verdict(day)
    assert before == (sc._CAL_OPEN if edit == "closed" else sc._CAL_CLOSED)
    if edit == "extra":
        monkeypatch.setattr(dtu, "_parse_extra_trading_days", lambda: {day})
    else:
        _edit(world[0], _row(day, is_open=edit == "open"))
        _edit(world[0], _row(day, gate="MCX", exchanges=["MCX"], is_open=edit == "open"))
    assert await sc._ticker_calendar_verdict(day) == getattr(sc, f"_CAL_{verdict.upper()}")
    from backend.api.algo import market_cycle_calendar as cal
    assert await cal.market_day(day, "NSE") == (cal.OPEN if verdict == "open" else cal.CLOSED)


async def test_teardown_waits_for_a_later_close_or_evening_special(world):
    from backend.api.background_tasks import session_cycle as sc
    await ec.refresh()
    with _clock(_at(WD, 11)):
        rows = ec._effective_gate_rows("NON-MCX")
        assert msr.session_close(rows, "NSE", WD) == time(15, 45)  # #140: F&O close
        world[1].append({"date": WD, "start": time(18), "end": time(19, 15)})
        assert msr.session_close(rows, "NSE", WD) == time(19, 15)
        assert sc._ticker_window_end(WD) == time(23, 55)


async def test_daily_message_and_open_alert_follow_edits(world):
    from backend.api.algo.agent_fire_at import open_plan
    from backend.api.algo.grammar_tokens.action_send_market_status import _market_status_for_segment
    agent = SimpleNamespace(slug="market-open-nse", fire_at_time="09:15")
    now = _at(WD, 5, 35)
    await ec.refresh()
    assert open_plan(agent, now) == (True, "09:15")
    _edit(world[0], _row(WD, is_open=False, reason="state election"))
    got = await _market_status_for_segment("equity", now)
    assert got == {"open": False, "hours": None, "reason": "state election"}
    assert open_plan(agent, now)[0] is False
    world[0].pop()
    _edit(world[0], _row(WD, open_=time(11, 0)))
    assert (await _market_status_for_segment("equity", now))["hours"] == "11:00–15:30 IST"
    assert open_plan(agent, now) == (True, "11:00")
    world[0].pop()
    ec._cache_loaded_at = 0.0
    await ec.refresh()
    world[1].append({"date": WD, "start": time(0), "end": time(0)})
    assert open_plan(agent, now)[0] is False


async def test_simulator_block_follows_closed_rows(world, monkeypatch):
    from backend.api.routes import simulator
    from backend.shared.helpers import date_time_utils as dtu
    now = _at(WD, 11)
    monkeypatch.setattr(dtu, "timestamp_indian", lambda: now)
    with _clock(now):
        await ec.refresh()
        assert simulator._markets_currently_open()
        _edit(world[0], _row(WD, is_open=False))
        _edit(world[0], _row(WD, gate="MCX", exchanges=["MCX", "NCO"], is_open=False))
        await ec.refresh()
        assert not simulator._markets_currently_open()


async def test_next_market_open_follows_date_rows_and_extra_days(world, monkeypatch):
    from backend.api.algo import expiry_freeze as ef
    from backend.api.persistence import holidays_store
    from backend.shared.helpers import date_time_utils as dtu
    monkeypatch.setattr(holidays_store, "get_or_fetch_holidays", AsyncMock(return_value=set()))
    monkeypatch.setattr(ef, "_has_special_session", AsyncMock(return_value=False))
    assert (await ef.next_market_open_ist(date(2027, 1, 1), "NSE")).date() == date(2027, 1, 4)
    _edit(world[0], _row(date(2027, 1, 4), is_open=False))
    assert (await ef.next_market_open_ist(date(2027, 1, 1), "NSE")).date() == date(2027, 1, 5)
    monkeypatch.setattr(dtu, "_parse_extra_trading_days", lambda: {date(2027, 1, 2)})
    got = await ef.next_market_open_ist(date(2027, 1, 1), "NSE")
    assert (got.date(), got.time()) == (date(2027, 1, 2), time(8, 0))


@pytest.mark.parametrize("day_offset", [-1, 1])
async def test_currency_row_for_another_day_leaves_cds_alone(world, day_offset):
    other = date.fromordinal(WD.toordinal() + day_offset)
    _edit(world[0], _row(other, gate="CURRENCY", exchanges=["CDS"], is_open=False))
    await ec.refresh()
    with _clock(_at(WD, 11)):
        assert ec.is_exchange_open("CDS") and ec.is_any_segment_open(["CDS"])


@pytest.mark.parametrize("kind,end", [("special", time(12, 0)), ("extra", time(15, 45))])
async def test_teardown_on_a_weekend_that_level_two_opens(world, monkeypatch, kind, end):
    from backend.shared.helpers import date_time_utils as dtu
    sat = date(2027, 1, 2)
    await ec.refresh()
    with _clock(_at(sat, 11)):
        assert msr.session_close(ec._effective_gate_rows("NON-MCX"), "NSE", sat) is None
        if kind == "special":
            world[1].append({"date": sat, "start": time(10), "end": time(12)})
        else:
            monkeypatch.setattr(dtu, "_parse_extra_trading_days", lambda: {sat})
        assert msr.session_close(ec._effective_gate_rows("NON-MCX"), "NSE", sat) == end


async def test_special_session_ends_with_a_close_event_and_final_ltp(world, monkeypatch):
    from backend.api.algo import market_lifecycle as ml
    from backend.api.helpers.segment_cfg import snapshot_mid_session
    world[1].append({"date": HOL, "start": time(10), "end": time(11)})
    clock = {"now": _at(HOL, 10, 30)}
    monkeypatch.setattr(ml, "timestamp_indian", lambda: clock["now"])
    monkeypatch.setattr(ml, "_persist_audit_rows", AsyncMock())
    life, fired = ml.MarketLifecycle(), []

    async def _close(exchange, event_type):
        fired.append((exchange, event_type, snapshot_mid_session("NSE", True)))

    life.register("nse:close", _close)
    await ec.refresh()
    with _clock(clock["now"]):
        await life.poll()
        assert snapshot_mid_session("NSE", True)
    clock["now"] = _at(HOL, 11, 1)
    with _clock(clock["now"]):
        await life.poll()
    assert fired == [("nse", "close", False)]


async def test_holiday_pollers_pick_up_a_changed_set_with_a_warm_cache():
    from backend.api.background_tasks import perf_refresh, ticker_watchdog
    seg = [{"holiday_exchange": "NSE", "exchanges": {"NSE"},
            "hours_start": time(8), "hours_end": time(15, 30)}]
    cache = {"NSE": set()}
    await perf_refresh._bg_warm_holiday_cache(cache, seg, lambda e: {HOL})
    assert cache["NSE"] == {HOL}
    cache = {"NSE": set()}
    from unittest.mock import patch
    with patch.object(ticker_watchdog, "_get_segments", lambda: seg):
        await ticker_watchdog._watchdog_check_market_open(cache, [date.today().year], lambda e: {HOL})
    assert cache["NSE"] == {HOL}
