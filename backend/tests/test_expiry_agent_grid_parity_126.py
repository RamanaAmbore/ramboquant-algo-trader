"""#126: the legs the auto-close agent stages are the legs the Expiry-close grid
shows as "to close", with the same quantities. Two independent runs over fresh
copies of one book: the agent path (`scan_positions`, the exchange filter and
`run_close_cycles` down to the held order, as `_action_live_expiry_auto_close`
does, one exchange per agent) and the grid path (`build_plan` with its own
scan, then `present`, as `GET /api/expiry/close-plan` does). Quantities here
are below the freeze limit; above it a cycle stages the first slice only."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry, expiry_close_plan as cp
from backend.api.algo.expiry import ExpiryEngine, FuturePosition, OptionPosition
from backend.api.algo.expiry_cycles import run_close_cycles
from backend.api.helpers.leg_key import leg_key
from backend.shared.helpers.date_time_utils import timestamp_indian

A1, A2 = "XA0001", "XB0002"          # synthetic; their masks differ
SPOTS = {"GOLD": 100000.0, "SILVER": 200000.0, "NIFTY": 25000.0}   # CRUDEOIL: unknown


def _opt(acct, exchange, underlying, typ, strike, qty):
    return OptionPosition(
        account=acct, tradingsymbol=f"{underlying}99XXX{strike}{typ}", exchange=exchange,
        instrument_type=typ, underlying=underlying, strike=float(strike),
        expiry=timestamp_indian().date(), quantity=qty, product="NRML", ltp=1.0)


def _book():
    options = [
        # MCX partial netting (long against short calls), on two accounts
        _opt(A1, "MCX", "GOLD", "CE", 90000, 2), _opt(A1, "MCX", "GOLD", "CE", 95000, -3),
        _opt(A2, "MCX", "GOLD", "CE", 95000, -1),
        # near the money and out of the money
        _opt(A2, "MCX", "GOLD", "PE", 99000, -2), _opt(A2, "MCX", "GOLD", "PE", 50000, -1),
        # just out of the money, inside the ITM buffer
        _opt(A1, "MCX", "GOLD", "PE", 99900, -4),
        # offset by a future
        _opt(A1, "MCX", "SILVER", "CE", 180000, 3),
        # unknown underlying price
        _opt(A1, "MCX", "CRUDEOIL", "CE", 5000, -1),
        # NFO: never netted; the same symbol on two accounts
        _opt(A1, "NFO", "NIFTY", "CE", 24000, 75), _opt(A1, "NFO", "NIFTY", "CE", 24100, -75),
        _opt(A2, "NFO", "NIFTY", "CE", 24000, -150), _opt(A2, "NFO", "NIFTY", "PE", 20000, -75),
    ]
    futures = [FuturePosition(account=A1, tradingsymbol="SILVER99XXXFUT", underlying="SILVER",
                              quantity=-2, product="NRML")]
    return options, futures


def _patches():
    stack = ExitStack()
    for target, kwargs in (
        ("_fetch_option_positions", {"autospec": True, "side_effect": lambda self: _book()[0]}),
        ("_fetch_future_positions", {"autospec": True, "side_effect": lambda self: _book()[1]}),
        ("_fetch_underlying_ltps", {"autospec": True, "side_effect": lambda self, legs: dict(SPOTS)}),
    ):
        stack.enter_context(patch.object(ExpiryEngine, target, **kwargs))
    stack.enter_context(patch.object(expiry, "_future_matches_option_devolvement",
                                     lambda o, f: True))
    stack.enter_context(patch.multiple("backend.shared.helpers.settings",
                                       get_float=lambda k, d=0.0: d,
                                       get_string=lambda k, d="": d))
    return stack


async def _agent_list() -> dict[str, int]:
    """leg_key -> signed quantity the agent stages (long legs positive)."""
    staged = AsyncMock(return_value=1)
    agent = SimpleNamespace(id=7, slug="expiry-close", name=None)
    now = datetime.now(timezone.utc)
    with patch.object(expiry, "record_held_order", staged), \
            patch.object(expiry, "expiry_close_held", return_value=True), \
            patch.object(expiry, "_exp_leg_in_flight_this_session", AsyncMock(return_value=False)), \
            patch("backend.api.algo.actions_live._al_agent_close_recently_cancelled_this_session",
                  AsyncMock(return_value=False)), \
            patch.object(ExpiryEngine, "_flush_staged_hold_alerts", AsyncMock()):
        for exchange in ("MCX", "NFO"):
            engine = ExpiryEngine(agent_id=agent.id, agent_slug=agent.slug)
            legs = [p for p in engine.scan_positions() if p.exchange == exchange]
            ran = await run_close_cycles(
                agent, engine, legs, SimpleNamespace(now=now),
                fetch_rows=AsyncMock(return_value=[]),
                minutes_resolvers={exchange: lambda shim, _: 65.0},
                close_resolver=lambda e, d: now + timedelta(minutes=65))
            assert ran == {exchange: 1}
    out = {}
    for call in staged.await_args_list:
        kw = call.kwargs
        key = leg_key(kw["account"], kw["exchange"], kw["symbol"], kw["product"])
        assert key not in out
        out[key] = kw["qty"] if kw["side"] == "SELL" else -kw["qty"]
    return out


async def _grid_plan() -> dict:
    async def _no_instruments():
        return []
    with patch("backend.api.algo.derivatives._load_instruments_items", _no_instruments):
        plan = await cp.build_plan(datetime.now(timezone.utc),
                                   fetch_rows=AsyncMock(return_value=[]),
                                   close_resolver=lambda exchange, day: None)
    return cp.present(plan, "ALL")


def _grid_list(plan) -> dict[str, dict[str, int]]:
    return {ex["exchange"]: {leg["leg_key"]: leg["residual_qty"]
                             for leg in ex["legs"] if leg["needs_close"]}
            for ex in plan["exchanges"]}


def _key(acct, exchange, symbol):
    return leg_key(acct, exchange, symbol, "NRML")


@pytest.mark.asyncio
async def test_agent_list_equals_grid_list_for_mcx_and_nfo():
    with _patches():
        agent = await _agent_list()
        plan = await _grid_plan()
    grid = _grid_list(plan)
    assert {ex["status"] for ex in plan["exchanges"]} == {"ok"}
    assert agent == {**grid["MCX"], **grid["NFO"]}
    # and the list itself, so two empty or equally wrong lists cannot pass
    assert grid["NFO"] == {
        _key(A1, "NFO", "NIFTY99XXX24000CE"): 75,
        _key(A1, "NFO", "NIFTY99XXX24100CE"): -75,
        _key(A2, "NFO", "NIFTY99XXX24000CE"): -150,
    }
    assert grid["MCX"] == EXPECTED_MCX
    reasons = {leg["symbol"]: leg["reason_code"] for leg in plan["exchanges"][0]["legs"]}
    assert reasons["GOLD99XXX99900PE"] == "ITM+buffer"
    unknown = [leg for ex in plan["exchanges"] for leg in ex["legs"] if leg["moneyness"] == "UNKNOWN"]
    assert [leg["symbol"] for leg in unknown] == ["CRUDEOIL99XXX5000CE"]


EXPECTED_MCX = {
    _key(A1, "MCX", "GOLD99XXX95000CE"): -1,
    _key(A1, "MCX", "GOLD99XXX99900PE"): -4,
    _key(A2, "MCX", "GOLD99XXX95000CE"): -1,
    _key(A1, "MCX", "SILVER99XXX180000CE"): 1,
}
