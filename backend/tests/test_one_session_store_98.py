"""#98: `exchange_schedule` date rows are the ONE way to declare a special or
changed session. Every reader gets the same answer; the old stores are gone.
"""
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo.agent_engine_windows import _ae_segment_flags
from backend.api.algo.expiry_cycle_offsets import resolved_close_utc
from backend.api.helpers import exchange_clock, schedule_store
from backend.api.helpers import market_status_resolver as msr
from backend.shared.helpers import date_time_utils as dtu
from backend.shared.helpers.utils import config

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 29)  # Tuesday, US winter
SUN = date(2026, 11, 8)
CASES = {"MCX": ("commodity", "mcx", "MCX"), "NFO": ("equity", "nse", "NON-MCX")}


def _row(gate, day, open_t, close_t, **extra):
    exchanges = {"MCX": ["MCX", "NCO"], "CURRENCY": ["CDS", "BCD"]}.get(
        gate, ["NSE", "BSE", "NFO", "BFO"])
    row = {"gate": gate, "exchanges": exchanges, "date": day, "is_open": True,
           "open_time": open_t, "close_time": close_t, "reason": None, "source": "operator",
           "weekdays": None, "snapshot_time": None, "snapshot_reset_time": time(8),
           "session_name": "regular"}
    return SimpleNamespace(**{**row, **extra})


def _defaults(nse_close=time(15, 30)):
    return [_row("MCX", None, time(8), time(23, 30), source="system"),
            _row("NON-MCX", None, time(8), nse_close, source="system")]


def _closes(exchange, rows, at=time(10, 0), day=DAY):
    segment, prefix, _gate = CASES[exchange]
    now = datetime.combine(day, at, tzinfo=IST)
    with patch.object(exchange_clock, "_CACHE", rows), \
            patch.object(exchange_clock, "_now_ist", lambda: now), \
            patch("backend.brokers.broker_apis.fetch_holidays", lambda *_: set()):
        flags = _ae_segment_flags(segment, config["market_segments"][segment], now)
        assert flags[f"{prefix}_open"]
        window = now + timedelta(minutes=flags[f"minutes_until_{prefix}_close"])
        close = resolved_close_utc(exchange, day).astimezone(IST)
    return window.time(), close.time()


@pytest.mark.parametrize("exchange, regular, default_close", [
    ("MCX", time(23, 55), time(15, 30)),
    ("NFO", time(15, 30), time(15, 0)),
])
def test_a_today_pin_never_splits_window_and_close(exchange, regular, default_close):
    """The MCX pin copies the stored default (23:30 in winter): the DST close
    wins. The NON-MCX default was shortened to 15:00 today: the pin keeps 15:30."""
    pinned = time(23, 30) if exchange == "MCX" else time(15, 30)
    pin = _row(CASES[exchange][2], DAY, time(8), pinned, source="system",
               reason="pinned: default shortened")
    window, close = _closes(exchange, _defaults(default_close) + [pin])
    assert window == close == regular


@pytest.mark.parametrize("exchange", ["MCX", "NFO"])
def test_a_declared_special_day_gives_one_close(exchange):
    dated = _row(CASES[exchange][2], DAY, time(9, 30), time(11, 0))
    assert _closes(exchange, _defaults() + [dated]) == (time(11), time(11))


def test_a_special_sunday_is_a_trading_day_from_the_schedule_alone():
    rows = _defaults() + [_row("NON-MCX", SUN, time(14, 20), time(15, 40))]
    with patch.object(exchange_clock, "_CACHE", rows):
        assert dtu.is_trading_day(SUN, set()) is True
        assert dtu.is_trading_day(SUN, set(), exchange="NSE") is True
        assert dtu.is_trading_day(SUN, set(), exchange="NON-MCX") is True
        assert dtu.is_trading_day(SUN, set(), exchange="MCX") is False
        assert msr.day_override(SUN, "NFO") is True
        assert msr.close_override("NFO", SUN) == time(15, 40)


def test_a_closed_row_or_pin_does_not_make_a_trading_day():
    rows = [_row("NON-MCX", SUN, None, None, is_open=False),
            _row("MCX", SUN, time(8), time(23, 30), source="system", reason="pinned: x")]
    with patch.object(exchange_clock, "_CACHE", rows):
        assert dtu.is_trading_day(SUN, set(), exchange="NSE") is False
        assert dtu.is_trading_day(SUN, set(), exchange="MCX") is False


@pytest.mark.parametrize("today", [DAY, DAY + timedelta(days=1)])
async def test_a_special_day_leaves_the_prev_close_cutoff_alone(today):
    """The settlement cutoff comes from the default rows' reset time, on the
    special day itself and the day after."""
    special = _row("NON-MCX", DAY, time(18), time(19), snapshot_reset_time=time(7))
    now = datetime.combine(today, time(11), tzinfo=IST)
    got = []
    for rows in (_defaults(), _defaults() + [special]):
        with patch.object(exchange_clock, "_CACHE", rows), \
                patch.object(exchange_clock, "_now_ist", lambda: now), \
                patch.object(exchange_clock, "refresh", AsyncMock()):
            got.append(await exchange_clock.settlement_cutoff_for("NON-MCX"))
    assert got[0] == got[1]


def test_an_edited_feed_row_belongs_to_the_operator():
    """The feed removes only its own rows: an edit must take the row from it,
    even when the page echoes the old source back."""
    from backend.api.routes.exchange_schedule_guards import resolved_source
    feed = SimpleNamespace(source="nse_auto", close_time=time(23, 55))
    assert resolved_source(feed, feed) == "operator"


# ── migration of the two old stores ─────────────────────────────────────────

DEFAULT_DICTS = {
    "NON-MCX": {"exchanges": ["NSE", "BSE", "NFO", "BFO", "CDS", "BCD"], "open_time": time(8),
                "close_time": time(15, 30), "snapshot_reset_time": time(8)},
    "MCX": {"exchanges": ["MCX", "NCO"], "open_time": time(8), "close_time": time(23, 30),
            "snapshot_reset_time": time(8)},
    "CURRENCY": {"exchanges": ["CDS", "BCD"], "open_time": time(8), "close_time": time(17),
                 "snapshot_reset_time": time(8)},
}


def _special(exchange, day, start, end, reason="r", source=None):
    return {"exchange": exchange, "date": day, "start_time": start, "end_time": end,
            "reason": reason, "source": source}


def _plan(specials=(), csv=(), taken=()):
    return schedule_store.plan_migration(list(specials), set(csv), DEFAULT_DICTS, set(taken))


def _by(rows):
    return {(r["gate"], r["date"], r["session_name"]): r for r in rows}


def test_a_special_window_moves_to_its_gates():
    got = _by(_plan([_special("NSE", SUN, time(14, 20), time(15, 40)),
                     _special("MCX", SUN, time(14, 20), time(15, 30))]))
    assert set(got) == {("NON-MCX", SUN, "special"), ("CURRENCY", SUN, "special"),
                        ("MCX", SUN, "special")}
    assert got["MCX", SUN, "special"]["exchanges"] == ["MCX", "NCO"]
    assert (got["NON-MCX", SUN, "special"]["open_time"],
            got["NON-MCX", SUN, "special"]["close_time"]) == (time(14, 20), time(15, 40))
    assert got["MCX", SUN, "special"]["snapshot_reset_time"] == time(8)


def test_a_zero_width_row_becomes_a_closed_row():
    [row] = _plan([_special("MCX", DAY, time(0), time(0), source="nse_auto")])
    assert (row["is_open"], row["open_time"]) == (False, None)
    assert row["close_time"] == time(23, 55)  # usual close: day-end teardown unchanged
    assert row["source"] == "nse_auto" and row["session_name"] == "holiday_feed"


def test_a_real_window_beats_a_zero_width_row_of_the_same_day():
    """Muhurat on an evening-closed holiday: the window is open, never closed."""
    rows = _plan([_special("MCX", SUN, time(0), time(0), source="nse_auto"),
                  _special("MCX", SUN, time(18), time(19))])
    assert [(r["is_open"], r["open_time"]) for r in rows] == [(True, time(18))]


def test_two_windows_on_one_day_keep_both():
    rows = _plan([_special("MCX", DAY, time(9), time(10)),
                  _special("MCX", DAY, time(18), time(19))])
    assert [r["session_name"] for r in rows] == ["special", "special_2"]


def test_an_extra_trading_day_becomes_default_hours_with_dst_close():
    got = _by(_plan(csv=[DAY]))
    assert set(got) == {("NON-MCX", DAY, "extra_day"), ("MCX", DAY, "extra_day"),
                        ("CURRENCY", DAY, "extra_day")}
    assert got["MCX", DAY, "extra_day"]["close_time"] == time(23, 55)
    assert got["NON-MCX", DAY, "extra_day"]["open_time"] == time(8)
    assert got["NON-MCX", DAY, "extra_day"]["close_time"] == time(15, 30)


def test_a_special_session_wins_over_the_csv_day():
    got = _by(_plan([_special("NSE", SUN, time(14, 20), time(15, 40))], csv=[SUN]))
    assert set(got) == {("NON-MCX", SUN, "special"), ("CURRENCY", SUN, "special"),
                        ("MCX", SUN, "extra_day")}


def test_a_gate_and_date_with_a_schedule_row_is_left_alone():
    assert _plan([_special("MCX", SUN, time(14), time(15))], taken={("MCX", SUN)}) == []


def test_an_unread_exchange_key_is_not_migrated():
    assert _plan([_special("BSE", SUN, time(14), time(15))]) == []


# ── no reader of the old stores is left ─────────────────────────────────────

def test_old_store_readers_are_gone():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1]
    banned = ("fetch_special_sessions", "_read_special_sessions", "MarketSpecialSession",
              "extra_trading_days", "special_session_ttl", "special_sessions=")
    allowed = {"api/helpers/schedule_store.py"}  # the migration names them once
    hits = [f"{p.relative_to(root)}: {word}"
            for p in root.rglob("*.py")
            if "tests" not in p.parts and p.relative_to(root).as_posix() not in allowed
            for word in banned if word in p.read_text()]
    assert hits == []


def test_admin_and_feed_write_through_the_one_writer():
    import pathlib
    api = pathlib.Path(__file__).resolve().parents[1] / "api"
    route = (api / "routes/exchange_schedule.py").read_text()
    assert "schedule_store.write_row(" in route and "session.add(" not in route
    assert "sync_evening_closed(" in (api.parent / "brokers/broker_apis.py").read_text()


# ── conn service: a failed schedule read never reads "closed" ───────────────

@pytest.mark.asyncio
async def test_conn_verdict_is_unknown_when_the_schedule_cannot_be_read():
    from backend.brokers import broker_apis
    from backend.brokers.service import calendar_gate, schedule_gate

    async def _boom(_day):
        raise OSError("db down")

    async def _none(*_a, **_k):
        return set()

    schedule_gate.reset()
    with patch.object(schedule_gate, "_read_dated_rows", _boom), \
            patch.object(broker_apis, "_read_market_holidays_async", _none):
        got = await calendar_gate.conn_calendar_verdict(SUN)
    schedule_gate.reset()
    assert got == calendar_gate.CAL_UNKNOWN
