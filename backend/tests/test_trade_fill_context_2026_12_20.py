"""trade_fills.context — cached-only market snapshot (slice 5).

Real sqlite DB + real models; ticker / ohlcv reads are the only seams patched
(they are cache reads, not broker calls); the positions frame is the real
`PositionsResponse` struct stored in the real in-process cache.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

pytestmark = [pytest.mark.asyncio, pytest.mark.filterwarnings("ignore::pytest.PytestWarning")]

RAW = "ZG0790"
SYM = "NIFTY26DEC25000CE"


@compiles(JSONB, "sqlite")
def _jsonb_sqlite(t, c, **k):
    return "JSON"


@compiles(ARRAY, "sqlite")
def _array_sqlite(t, c, **k):
    return "JSON"


@pytest_asyncio.fixture
async def factory():
    import backend.api.models  # noqa: F401
    import backend.api.models_trade_fills  # noqa: F401
    from backend.api.database import Base
    from backend.shared.helpers.utils import register_accounts
    register_accounts([RAW, "ZJ6294"])
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    names = ("agents", "strategies", "algo_orders", "algo_order_events", "trade_fills",
             "market_report", "news_headlines")
    async with eng.begin() as c:
        await c.run_sync(lambda sc: Base.metadata.create_all(sc, tables=[Base.metadata.tables[n] for n in names]))
    yield async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    await eng.dispose()


@pytest.fixture(autouse=True)
def seams(monkeypatch):
    import backend.api.algo.trade_fill_context as tc
    ticks = {"NIFTY 50": 25100.0, "NIFTY BANK": 56000.0, "INDIA VIX": 13.5, SYM: 120.0}
    monkeypatch.setattr(tc, "_tick_ltp", lambda sym: ticks.get(sym))
    closes = {"NIFTY 50": 25000.0, "NIFTY BANK": 56500.0, "INDIA VIX": 14.0}

    async def prev(sym, exch, d):
        return closes.get(sym)
    monkeypatch.setattr(tc, "_prev_close", prev)
    from backend.api import cache
    cache.invalidate("positions")
    yield ticks
    cache.invalidate("positions")


def _kite(trade_id, order_id="O1", qty=75, price=101.5, side="BUY", ago_s=0.0):
    ts = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30) - timedelta(seconds=ago_s)).replace(tzinfo=None)
    return {"trade_id": trade_id, "order_id": order_id, "exchange": "NFO", "tradingsymbol": SYM,
            "product": "NRML", "average_price": price, "quantity": qty, "transaction_type": side,
            "fill_timestamp": ts, "exchange_timestamp": ts, "order_timestamp": ts}


def _put_positions(qty, account=RAW, symbol=SYM, last=119.0, ul=25090.0):
    from backend.api import cache
    from backend.api.schemas import PositionRow, PositionsResponse
    row = PositionRow(account=account, tradingsymbol=symbol, exchange="NFO", product="NRML",
                      quantity=qty, average_price=100.0, pnl=0.0, last_price=last,
                      day_change_percentage=-2.5, underlying_ltp=ul)
    cache.put("positions", PositionsResponse(rows=[row], summary=[], refreshed_at="x"), 30)


async def _record(factory, rows):
    from backend.api.algo.trade_fills import record_account_fills
    async with factory() as s:
        return await record_account_fills(s, "kite", RAW, rows)


async def _fills(factory):
    from backend.api.models_trade_fills import TradeFill
    async with factory() as s:
        return (await s.execute(select(TradeFill).order_by(TradeFill.trade_id))).scalars().all()


@pytest.fixture
def no_grace(monkeypatch):
    import backend.api.algo.trade_fills as tf
    monkeypatch.setattr(tf, "_UNRESOLVED_GRACE_S", 0.0)


async def _seed_report_and_news(factory):
    from backend.api.models import MarketReport, NewsHeadline
    now = datetime.now(timezone.utc)
    async with factory() as s:
        s.add(MarketReport(id=1, content="x", cycle_date="d", refreshed_at="r", generated_at=now))
        for i in range(7):
            s.add(NewsHeadline(link=f"https://n/{i}", title=f"t{i}", published_at=now - timedelta(minutes=i)))
        await s.commit()


async def test_context_shape_live_fill(factory, no_grace):
    await _seed_report_and_news(factory)
    _put_positions(75)                                   # frame built AFTER the fill -> already contains it
    await _record(factory, [_kite("T1", ago_s=10)])
    f = (await _fills(factory))[0]
    c = f.context
    assert c["v"] == 1 and c["quality"] == "live" and c["as_of"] == "fill" and f.quality == "live"
    assert c["indices"]["NIFTY"] == {"ltp": 25100.0, "day_change_pct": 0.4}
    assert c["indices"]["BANKNIFTY"]["day_change_pct"] == pytest.approx(-0.885, abs=1e-3)
    assert c["indices"]["SENSEX"] == {"ltp": None, "day_change_pct": None}
    assert c["vix"]["ltp"] == 13.5
    assert c["underlying"]["root"] == "NIFTY" and c["underlying"]["ltp"] == 25100.0
    assert c["instrument"]["ltp"] == 120.0 and c["instrument"]["day_change_pct"] == -2.5
    assert c["instrument"]["oi"] is None and c["instrument"]["iv"] is None
    assert c["market_report_date"] and c["news_ids"] == [f"https://n/{i}" for i in range(5)]
    assert c["position"]["after"] == 75 and c["position"]["before"] == 0
    assert "captured_at" in c and c["fill_lag_s"] < 30


async def test_delayed_fill_is_stamped_as_capture_time_not_fill_time(factory, no_grace):
    await _record(factory, [_kite("T1", ago_s=300)])
    f = (await _fills(factory))[0]
    assert f.quality == "delayed"
    assert f.context["quality"] == "delayed" and f.context["as_of"] == "capture"
    assert f.context["fill_lag_s"] >= 290 and f.context["captured_at"]


async def test_fill_just_under_threshold_stays_live(factory, no_grace):
    await _record(factory, [_kite("T1", ago_s=40)])
    f = (await _fills(factory))[0]
    assert f.quality == "live" and f.context["as_of"] == "fill"


async def test_missing_sources_are_null_not_guessed(factory, no_grace, seams):
    seams.clear()                               # cold ticker
    await _record(factory, [_kite("T1")])       # no positions frame, no report/news tables seeded
    c = (await _fills(factory))[0].context
    assert c["indices"]["NIFTY"] == {"ltp": None, "day_change_pct": None}
    assert c["vix"] == {"ltp": None, "day_change_pct": None}
    assert c["position"] is None and c["market_report_date"] is None and c["news_ids"] == []
    assert c["instrument"]["ltp"] is None


async def test_position_before_after_with_fills_newer_than_the_frame(factory, no_grace):
    _put_positions(75)                          # frame built ~now, reflects fill T1 only
    await _record(factory, [_kite("T1", qty=75, ago_s=10)])
    # two more fills arrive in one batch, newer than the frame, which therefore does not contain them
    await _record(factory, [_kite("T2", qty=25, side="SELL"), _kite("T3", qty=10, side="SELL")])
    got = {f.trade_id: f.context["position"] for f in await _fills(factory)}
    assert (got["T1"]["before"], got["T1"]["after"]) == (0, 75)
    assert got["T3"]["after"] - got["T3"]["before"] == -10


async def test_stale_positions_frame_is_not_used(factory, no_grace):
    from backend.api import cache
    _put_positions(75)
    cache._store["positions"] = (cache._store["positions"][0] - 500, cache._store["positions"][1])  # expired long ago
    await _record(factory, [_kite("T1")])
    assert (await _fills(factory))[0].context["position"] is None


async def test_other_account_positions_never_leak(factory, no_grace):
    _put_positions(999, account="ZJ6294")
    await _record(factory, [_kite("T1")])
    p = (await _fills(factory))[0].context["position"]
    assert p is None or (p["before"] == 0 and p["after"] == 75)   # base 0 (this account has no rows), never 999


async def test_context_contains_no_account_identifier(factory, no_grace):
    _put_positions(75)
    await _seed_report_and_news(factory)
    await _record(factory, [_kite("T1")])
    f = (await _fills(factory))[0]
    blob = json.dumps(f.context)
    assert RAW not in blob and f.account_key not in blob and "ZG" not in blob


async def test_context_failure_never_blocks_the_fill_row(factory, no_grace, monkeypatch):
    import backend.api.algo.trade_fill_context as tc
    log = []
    monkeypatch.setattr(tc.logger, "warning", lambda msg, *a: log.append(msg % a))

    async def boom(*a, **k):
        raise RuntimeError("ZG0790 exploded")
    monkeypatch.setattr(tc, "_market_block", boom)
    st = await _record(factory, [_kite("T1")])
    f = (await _fills(factory))[0]
    assert st["inserted"] == 1 and f.context is None
    assert log and all(RAW not in m and "exploded" not in m for m in log)


async def test_per_fill_failure_degrades_only_that_fill(factory, no_grace, monkeypatch):
    import backend.api.algo.trade_fill_context as tc
    real = tc._position_block

    def flaky(f, *a, **k):
        if f["trade_id"] == "T2":
            raise ValueError("x")
        return real(f, *a, **k)
    monkeypatch.setattr(tc, "_position_block", flaky)
    await _record(factory, [_kite("T1"), _kite("T2")])
    got = {f.trade_id: f.context for f in await _fills(factory)}
    assert got["T1"] is not None and got["T2"] is None


def test_context_module_makes_no_broker_calls():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "api" / "algo" / "trade_fill_context.py").read_text()
    for banned in ("get_broker", "broker.trades", "_fetch_orders", "kite.quote", ".ltp(", "get_or_fetch("):
        assert banned not in src, banned


# ── tick freshness: a dead ticker / closed segment's last tick is null, never a quote ──

class _FakeTicker:
    """In-process ticker surface (TickerManager shape): ltp, token map, wall-clock tick ages."""
    def __init__(self, ltp, age_s):
        import time
        self._ltp, self._tick_age = ltp, ({7: time.time() - age_s} if age_s is not None else {})

    def get_ltp_by_sym(self, sym):
        return self._ltp

    def get_token_for_sym(self, sym):
        return 7


@pytest.mark.parametrize("age,expect", [(5.0, 25100.0), (500.0, None), (None, None)])
def test_tick_older_than_the_max_age_or_of_unknown_age_is_null(monkeypatch, age, expect):
    import backend.api.algo.trade_fill_context as tc
    import backend.brokers.kite_ticker as kt
    monkeypatch.undo()                                  # drop the autouse `_tick_ltp` stub
    monkeypatch.setattr(kt, "get_ticker", lambda: _FakeTicker(25100.0, age))
    assert tc._tick_ltp("NIFTY 50") == expect


def test_tick_age_reads_the_mmap_slot_table(monkeypatch):
    import time
    import backend.api.algo.trade_fill_context as tc

    class _Reader:
        def iter_active(self):
            yield 7, 1.0, 0.0, 0.0, time.time_ns() - int(3e9)
            yield 8, 1.0, 0.0, 0.0, time.time_ns() - int(900e9)

    class _Mmap:
        def _open_reader(self):
            return _Reader()
    assert 2.5 < tc._tick_age_s(_Mmap(), 7) < 5.0
    assert tc._tick_age_s(_Mmap(), 8) > 800
    assert tc._tick_age_s(_Mmap(), 99) is None and tc._tick_age_s(_Mmap(), None) is None
