"""#146: the Exp Close grid previews the SELECTED expiry as if it were today.

The closing engine stays today-only: the preview reads and classifies, it
never stages or places an order.
"""
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry, expiry_close_plan as cp, expiry_close_preview as pv
from backend.api.algo.expiry import ExpiryEngine, FuturePosition, OptionPosition
from backend.api.routes import expiry as route

A1, A2 = "ZG0790", "ZJ6294"
FAR = date(2027, 3, 30)          # never "today"
SPOT = {"NIFTY": 25000.0, "CRUDEOIL": 6000.0}


def _opt(strike, typ, qty, root="NIFTY", acct=A1, exp=FAR):
    return OptionPosition(account=acct, tradingsymbol=f"{root}27MAR{strike}{typ}",
                          exchange="MCX" if root == "CRUDEOIL" else "NFO", instrument_type=typ,
                          underlying=root, strike=float(strike), expiry=exp, quantity=qty, product="NRML")


def _fut(qty, root="CRUDEOIL", acct=A1, sym=None):
    return FuturePosition(account=acct, tradingsymbol=sym or f"{root}27APRFUT", underlying=root,
                          quantity=qty, product="NRML")


def _patches(options, futures, frames=(), fut_expiry=None):
    def _held(self):
        self._position_frames, self._dropped_legs = list(frames), []
        return list(options)
    return [
        patch.object(ExpiryEngine, "_fetch_option_positions", _held),
        patch.object(ExpiryEngine, "_fetch_future_positions", lambda self: list(futures)),
        patch.object(ExpiryEngine, "_get_instrument_info",
                     lambda self, e, sym: {"expiry": (fut_expiry or {}).get(sym)}),
        patch.object(ExpiryEngine, "_fetch_underlying_ltps", lambda self, p: dict(SPOT)),
        patch.object(expiry, "_future_matches_option_devolvement", lambda o, f: True),
        patch("backend.api.algo.derivatives._load_instruments_items", AsyncMock(return_value=[])),
        patch.multiple("backend.shared.helpers.settings",
                       get_float=lambda k, d=0.0: d, get_string=lambda k, d="": d),
    ]


async def _preview(options, futures=(), root="NIFTY", dates=(), frames=(), fut_expiry=None):
    ps = _patches(options, futures, frames, fut_expiry)
    for p in ps:
        p.start()
    try:
        return await pv.build_preview(root, dates, fetch_rows=AsyncMock(return_value=[]))
    finally:
        for p in reversed(ps):
            p.stop()


def _legs(plan, exchange):
    ex = next(e for e in plan["exchanges"] if e["exchange"] == exchange)
    return {leg["symbol"]: leg for leg in ex["legs"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("qty", [50, -50])
async def test_nfo_itm_and_near_money_close_far_otm_does_not(qty):
    legs = _legs(await _preview([
        _opt(24000, "CE", qty), _opt(26000, "PE", qty),      # ITM
        _opt(25100, "CE", qty), _opt(24900, "PE", qty),      # just out of the money (buffer)
        _opt(28000, "CE", qty), _opt(22000, "PE", qty),      # far OTM
    ]), "NFO")
    assert len(legs) == 6                                    # every leg is listed
    close = {s for s, leg in legs.items() if leg["needs_close"]}
    assert close == {"NIFTY27MAR24000CE", "NIFTY27MAR26000PE", "NIFTY27MAR25100CE", "NIFTY27MAR24900PE"}
    assert legs["NIFTY27MAR25100CE"]["moneyness"] != "ITM"   # near money, not merely ITM
    assert all(leg["qty"] == qty for leg in legs.values())


@pytest.mark.asyncio
async def test_mcx_option_fully_netted_against_a_future():
    legs = _legs(await _preview([_opt(5500, "CE", 100, "CRUDEOIL")], [_fut(-100)], "CRUDEOIL"), "MCX")
    opt, fut = legs["CRUDEOIL27MAR5500CE"], legs["CRUDEOIL27APRFUT"]
    assert not opt["needs_close"] and opt["residual_qty"] == 0
    assert opt["pair_id"] and opt["pair_id"] == fut["pair_id"]
    assert fut["option_type"] == "FUT" and not fut["needs_close"]


@pytest.mark.asyncio
async def test_mcx_partly_netted_leaves_a_residual():
    legs = _legs(await _preview([_opt(5500, "CE", 300, "CRUDEOIL")], [_fut(-100)], "CRUDEOIL"), "MCX")
    opt = legs["CRUDEOIL27MAR5500CE"]
    assert opt["needs_close"] and opt["residual_qty"] == 200 and opt["pair_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("root,exchange", [("NIFTY", "NFO"), ("CRUDEOIL", "MCX")])
async def test_a_future_with_no_option_is_listed_and_never_marked(root, exchange):
    plan = await _preview([], [_fut(-75, root, sym=f"{root}27MARFUT")], root)
    leg = _legs(plan, exchange)[f"{root}27MARFUT"]
    assert (leg["option_type"], leg["qty"], leg["needs_close"]) == ("FUT", -75, False)
    assert leg["reason"] == pv.FUTURE_REASON and A1 not in leg["leg_key"]


@pytest.mark.asyncio
async def test_selection_filters_underlying_and_expiry():
    book = [_opt(24000, "CE", 50), _opt(23000, "CE", 50, exp=date(2027, 4, 27)),
            _opt(5500, "CE", 100, "CRUDEOIL")]
    assert set(_legs(await _preview(book), "NFO")) == {"NIFTY27MAR24000CE", "NIFTY27MAR23000CE"}
    one = await _preview(book, dates=("2027-03-30",))
    assert set(_legs(one, "NFO")) == {"NIFTY27MAR24000CE"} and not _legs(one, "MCX")
    assert _legs(one, "NFO")["NIFTY27MAR24000CE"]["needs_close"]       # not today, still previewed


@pytest.mark.asyncio
async def test_no_positions_is_an_ok_empty_plan():
    plan = await _preview([])
    assert [(e["status"], e["legs"]) for e in plan["exchanges"]] == [("ok", []), ("ok", [])]


@pytest.mark.asyncio
async def test_a_failed_read_is_unavailable_not_empty():
    boom = AsyncMock(side_effect=RuntimeError("broker down"))
    plan = await pv.build_preview("NIFTY", scan=boom, fetch_rows=AsyncMock(return_value=[]))
    assert {e["status"] for e in plan["exchanges"]} == {"unavailable"}
    assert "failed" in plan["exchanges"][0]["note"]


@pytest.mark.asyncio
async def test_an_instrument_list_that_did_not_load_is_unavailable():
    frame = pd.DataFrame([{"exchange": "NFO", "tradingsymbol": "NIFTY27MAR24000CE", "quantity": 50}])
    plan = await _preview([], frames=[frame])
    assert plan["exchanges"][0]["status"] == "unavailable"
    assert "Instrument list of NFO" in plan["exchanges"][0]["note"]


def test_parse_selection():
    assert pv.parse_selection(" crudeoil_next ", "2027-04-01, 2027-03-30") == (
        "CRUDEOIL", ("2027-03-30", "2027-04-01"))
    assert pv.parse_selection(None, None) == ("", ())


# ---- route: selection and account scope -------------------------------------

async def _call(allowed, **kw):
    plan = await _preview([_opt(24000, "CE", 50, acct=A1), _opt(24000, "CE", -50, acct=A2)])
    with patch.object(route, "get_or_fetch", AsyncMock(return_value=plan)) as cache, \
            patch.object(route, "_allowed_accounts", AsyncMock(return_value=allowed)):
        out = await route.ExpiryController.close_plan.fn(None, request=object(), **kw)
    qtys = sorted(leg["qty"] for e in out["exchanges"] for leg in e["legs"])
    assert all(cp.REAL_ACCOUNT not in leg for e in out["exchanges"] for leg in e["legs"])
    return qtys, cache.await_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed,picked,qtys", [
    (None, None, [-50, 50]),
    (None, A2, [-50]),
    ([A1], None, [50]),            # trader scope
    ([A1], A2, []),                # a pick never widens the scope
    ([], None, []),
])
async def test_route_preview_account_scope(allowed, picked, qtys):
    got, key = await _call(allowed, underlying="nifty", expiry="2027-03-30", accounts=picked)
    assert got == qtys and key.endswith(":NIFTY:2027-03-30")


# ---- expiry filter on futures, shared partners, real cache ------------------

@pytest.mark.asyncio
async def test_selected_expiry_hides_an_unrelated_future_but_keeps_the_partner():
    days = {"NIFTY27MARFUT": FAR, "NIFTY27MAYFUT": date(2027, 5, 25)}
    plan = await _preview([_opt(24000, "CE", 50)],
                          [_fut(-75, "NIFTY", sym=s) for s in days], dates=("2027-03-30",), fut_expiry=days)
    assert set(_legs(plan, "NFO")) == {"NIFTY27MAR24000CE", "NIFTY27MARFUT"}
    # MCX: the partner's own expiry differs from the option's, and it still shows.
    plan = await _preview([_opt(5500, "CE", 100, "CRUDEOIL")], [_fut(-100)], "CRUDEOIL",
                          dates=("2027-03-30",), fut_expiry={"CRUDEOIL27APRFUT": date(2027, 4, 19)})
    assert set(_legs(plan, "MCX")) == {"CRUDEOIL27MAR5500CE", "CRUDEOIL27APRFUT"}


@pytest.mark.asyncio
async def test_two_expiries_sharing_one_future_are_netted_independently():
    later = _opt(5600, "CE", 100, "CRUDEOIL", exp=date(2027, 4, 27))
    plan = await _preview([_opt(5500, "CE", 100, "CRUDEOIL"), later], [_fut(-100)], "CRUDEOIL")
    mcx = plan["exchanges"][0]
    futs = [leg for leg in mcx["legs"] if leg["option_type"] == "FUT"]
    assert [f["qty"] for f in futs] == [-100, -100]          # never "200 of its 100"
    assert len({f["id"] for f in futs}) == 2
    assert [len(p["legs"]) for p in mcx["pairs"]] == [2, 2]
    assert len({p["pair_id"] for p in mcx["pairs"]}) == 2
    assert not any(leg["needs_close"] for leg in mcx["legs"])


@pytest.mark.asyncio
async def test_route_preview_through_the_real_cache():
    from backend.api import cache
    ps = _patches([_opt(24000, "CE", 50)], []) + [
        patch.object(cp, "_session_rows", AsyncMock(return_value=[])),
        patch.object(route, "_allowed_accounts", AsyncMock(return_value=None))]
    cache._store.pop(f"{route.PLAN_CACHE_KEY}:NIFTY:2027-03-30", None)
    for p in ps:
        p.start()
    try:
        out = await route.ExpiryController.close_plan.fn(
            None, request=object(), underlying="NIFTY", expiry="2027-03-30")
        assert [leg["symbol"] for e in out["exchanges"] for leg in e["legs"]] == ["NIFTY27MAR24000CE"]
    finally:
        cache._store.pop(f"{route.PLAN_CACHE_KEY}:NIFTY:2027-03-30", None)
        for p in reversed(ps):
            p.stop()


# ---- the closing engine is unchanged ----------------------------------------

async def _run_close_action(option):
    """The live close action over one held option; returns (scanned, close mock)."""
    from backend.api.algo import actions_live
    close = AsyncMock()
    ps = _patches([option], []) + [
        patch.object(actions_live, "_al_expiry_context_shim", lambda c: c),
        patch("backend.api.algo.grammar_tokens.metric_is_expiry_preclose_alert_window."
              "_expiry_preclose_exchanges", lambda *a: {"NFO", "MCX"}),
        patch("backend.api.algo.expiry_scan_guard.report_blind_scan", MagicMock()),
        patch("backend.api.algo.expiry_frame_flags.report_degraded_position_frames", MagicMock()),
        patch("backend.api.algo.expiry_scan_retry.report_unknown_moneyness",
              MagicMock(return_value=False)),
        patch("backend.api.algo.expiry_cycles.run_close_cycles", close),
    ]
    for p in ps:
        p.start()
    try:
        engine = ExpiryEngine()
        scanned = engine.scan_positions()
        await actions_live._action_live_expiry_auto_close(
            MagicMock(id=1, slug="x"), {}, {})
    finally:
        for p in reversed(ps):
            p.stop()
    return scanned, close


@pytest.mark.asyncio
async def test_engine_closes_today_only():
    from backend.shared.helpers.date_time_utils import timestamp_indian
    today = timestamp_indian().date()
    # Positive control: the same leg expiring today is selected and handed to the close.
    scanned, close = await _run_close_action(_opt(24000, "CE", 50, exp=today))
    assert [p.tradingsymbol for p in scanned] == ["NIFTY27MAR24000CE"]
    close.assert_awaited_once()
    # Not today: the preview says it would close, the engine does nothing.
    far = _opt(24000, "CE", 50)
    assert _legs(await _preview([_opt(24000, "CE", 50)]), "NFO")[far.tradingsymbol]["needs_close"]
    scanned, close = await _run_close_action(far)
    assert scanned == []
    close.assert_not_awaited()
