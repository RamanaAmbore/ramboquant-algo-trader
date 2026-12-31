"""Order-request priority wiring in backend/api: every broker call needed to
decide on or place an order runs at order priority, screen calls do not.

Each stub records `is_order_priority()` inside the broker method, i.e. in the
thread that would hit the broker throttle.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from backend.api.helpers import quote_gateway
from backend.brokers.priority import is_order_priority, order_priority

API = Path(__file__).resolve().parents[1] / "api"


class Rec:
    """Broker stand-in that notes the priority of every call."""

    broker_id = "zerodha_kite"

    def __init__(self, fail: tuple = ()):
        self.seen: list[tuple[str, bool]] = []
        self.fail = fail

    def __getattr__(self, name):
        def _call(*args, **kwargs):
            self.seen.append((name, is_order_priority()))
            if name in self.fail:
                raise RuntimeError(f"{name} down")
            if name in ("quote", "ltp"):
                return {k: {"last_price": 10.0} for k in args[0]}
            if name == "orders":
                return []
            return {}

        return _call

    def flags(self, name: str) -> list[bool]:
        return [high for n, high in self.seen if n == name]


@pytest.fixture(autouse=True)
def _clean_store():
    quote_gateway.reset_for_tests()
    yield
    quote_gateway.reset_for_tests()


def _mdb(rec):
    return patch("backend.brokers.registry.get_market_data_broker", lambda: rec)


def test_order_data_reads_are_high_and_screen_reads_stay_normal():
    rec = Rec()

    async def _go():
        await quote_gateway.order_quote(rec, ["NFO:A"], 0.0)
        await quote_gateway.gateway_quote(rec, ["NFO:B"], 5.0, "chain", order=True)
        with order_priority():   # a screen read never carries the mark over
            await quote_gateway.gateway_quote(rec, ["NFO:C"], 5.0, "quote-batch")

    asyncio.run(_go())
    assert rec.flags("quote") == [True, True, False]


def test_chase_broker_calls_are_high():
    from backend.api.algo.chase import _run

    rec = Rec()
    asyncio.run(_run(rec.order_status, "1"))
    assert rec.flags("order_status") == [True]


def test_chase_quote_source_is_high():
    from backend.api.algo.chase_quote_source import market_quote

    rec = Rec()
    with _mdb(rec):
        market_quote(["NFO:A"])
    assert rec.flags("quote") == [True]


def test_preflight_margin_reads_are_high():
    from backend.api.algo import actions_preflight as pf

    rec = Rec()

    async def _go():
        loop = asyncio.get_running_loop()
        await pf._preflight_fetch_basket_margin(rec, loop, [{}])
        await pf._preflight_fetch_account_margins(rec, loop, "equity")
        await pf._preflight_fetch_profile(rec, loop, "A")

    asyncio.run(_go())
    assert rec.flags("basket_order_margins") == [True]
    assert rec.flags("margins") == [True]
    assert rec.flags("profile") == [True]


def test_order_path_ltp_calls_are_high():
    from backend.api.algo.actions_live import _fetch_ltp
    from backend.api.routes.orders_place import _opl_price_from_broker

    rec = Rec()

    async def _go():
        await _fetch_ltp(rec, "NFO", "A", asyncio.get_running_loop())
        with _mdb(rec):
            await _opl_price_from_broker("A", "NFO")

    asyncio.run(_go())
    assert rec.flags("ltp") == [True, True]


def test_ticket_depth_ltp_fallback_is_high_but_shared_fetch_stays_normal():
    from backend.api.routes.quote import _fetch_ltp, _fetch_ltp_cached

    rec = Rec(fail=("quote",))
    with _mdb(rec):
        asyncio.run(_fetch_ltp_cached("NFO", "A", "NFO", "A"))
        assert rec.flags("ltp") == [True]
        rec.seen.clear()
        _fetch_ltp("NFO", "A")   # perf_refresh calls it directly
    assert rec.flags("quote") == [False]
    assert rec.flags("ltp") == [False]


def test_spread_check_default_quote_is_high():
    from backend.api.algo.spread_check import check_spreads

    rec = Rec()
    with _mdb(rec):
        asyncio.run(check_spreads([{"tradingsymbol": "A", "exchange": "NFO"}], 5.0))
    assert rec.flags("quote") == [True]


def test_close_intent_position_reads_are_high():
    from backend.api.algo.actions_live_hedge_helpers import _al_hedge_account_signal
    from backend.api.routes.orders_place import _fetch_net_position_row

    seen: list[bool] = []

    def _positions(*a, **kw):
        seen.append(is_order_priority())
        return [pd.DataFrame()]

    async def _go():
        await _fetch_net_position_row("A", "NFO", "ACC")
        await _al_hedge_account_signal("ACC")

    with patch("backend.brokers.broker_apis.fetch_positions", _positions):
        asyncio.run(_go())
    assert seen == [True, True]


def test_cancel_paths_are_high():
    from types import SimpleNamespace

    from backend.api.algo.actions_live import cancel_all_orders_scoped  # noqa: F401
    from backend.api.routes.orders import _rco_kill_live_mode
    from backend.api.routes.orders_gtt import _cancel_gtt

    rec = Rec()
    row = SimpleNamespace(account="ACC", broker_order_id="1")

    async def _go():
        await _rco_kill_live_mode(row)
        await _cancel_gtt("ACC", "9", "NFO")

    with patch("backend.brokers.registry.get_broker", lambda a: rec), \
         patch("backend.brokers.get_broker", lambda a: rec):
        asyncio.run(_go())
    assert rec.flags("cancel_order") == [True]
    assert rec.flags("cancel_gtt") == [True]


def test_priority_does_not_leak_into_a_task_created_after_an_order_call():
    from backend.api.routes.orders_place import _opl_price_from_broker

    async def _go():
        with _mdb(Rec()):
            await _opl_price_from_broker("A", "NFO")

        async def _later():
            return is_order_priority()

        return await asyncio.create_task(_later())

    assert asyncio.run(_go()) is False


@pytest.mark.parametrize("high", [True, False])
def test_per_account_fanout_keeps_the_callers_priority(high):
    from backend.shared.helpers.decorators import for_all_accounts

    class Conns:
        conn = {"A1": object(), "A2": object()}

    seen: list[bool] = []

    @for_all_accounts
    def _fetch(connections=Conns, account=None, kite=None):
        seen.append(is_order_priority())
        return account

    with order_priority(high):
        assert _fetch() == ["A1", "A2"]
    assert seen == [high, high]


def test_no_bare_order_broker_call_on_a_worker_thread():
    """Source guard for the route sites not driven above: an order-path broker
    method is never handed to a thread without the priority wrapper."""
    methods = r"(place_order|modify_order|cancel_order|basket_order_margins|margins|ltp)\b"
    bare = re.compile(
        r"(asyncio\.to_thread\(\s*|run_in_executor\(\s*None,\s*)(lambda:\s*)?broker\." + methods)
    files = [*API.glob("routes/orders*.py"), *API.glob("algo/actions*.py"),
             *API.glob("algo/order_release.py")]
    hits = [f"{p.name}: {m.group(0)}" for p in files for m in bare.finditer(p.read_text())]
    assert hits == []
