"""#110 / #126: the backend expiry close plan, its API and the leg join key.

Characterised first: the netting kept only residuals (no record of who
netted whom), the positions payload had no join key, and no endpoint served
the plan (`GET /api/expiry/close-plan` did not exist).
"""
import inspect
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import msgspec
import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry, expiry_close_plan as cp, expiry_net_pairs as pairs
from backend.api.algo.expiry import ExpiryEngine, FuturePosition, OptionPosition
from backend.api.helpers import leg_key as lk
from backend.api.schemas import PositionRow, PositionsResponse
from backend.shared.helpers.utils import mask_account

BACKEND = Path(expiry.__file__).parents[2]
NOW = datetime(2026, 12, 29, 17, 0, tzinfo=timezone.utc)
CLOSE = NOW + timedelta(minutes=70)
SPOT = 100000.0
A1, A2 = "ZG0790", "ZJ6294"


def _engine():
    eng = ExpiryEngine.__new__(ExpiryEngine)
    eng._ntm_buffer = 2.0
    return eng


def _opt(typ, qty, strike, exchange="MCX", underlying="GOLD", acct=A1, spot=SPOT):
    return OptionPosition(
        account=acct, tradingsymbol=f"{underlying}26DEC{int(strike)}{typ}", exchange=exchange,
        instrument_type=typ, underlying=underlying, strike=float(strike),
        expiry=date(2026, 12, 29), quantity=qty, product="NRML", ltp=1.0, underlying_ltp=spot)


def _settings():
    return patch.multiple("backend.shared.helpers.settings",
                          get_float=lambda k, d=0.0: d, get_string=lambda k, d="": d)


def _classified(*legs):
    with _settings():
        _engine().classify_prepared(list(legs), [])
    return list(legs)


def _row(i, symbol, status, acct=A1, detail="", broker_order_id="B1"):
    return SimpleNamespace(id=i, account=acct, symbol=symbol, status=status, detail=detail,
                           broker_order_id=broker_order_id)


def _plan(legs, exchange="MCX", **kw):
    return cp.build_exchange_plan(exchange, legs, close_utc=CLOSE, now_utc=NOW, **kw)


def _by_symbol(plan):
    return {leg["symbol"]: leg for leg in plan["legs"]}


# ---- leg key ---------------------------------------------------------------

def test_leg_key_formula_and_no_real_account():
    key = lk.leg_key(A1, "mcx", "gold26dec100000ce", "nrml")
    assert key == f"{mask_account(A1)}|MCX|GOLD26DEC100000CE|NRML" and A1 not in key


def _positions_response(*accounts):
    rows = [PositionRow(account=a, tradingsymbol="GOLD26DEC95000CE", exchange="MCX", product="NRML",
                        quantity=1, average_price=1.0, pnl=0.0) for a in accounts]
    return PositionsResponse(rows=rows, summary=[], refreshed_at="")


@pytest.mark.asyncio
@pytest.mark.parametrize("masked", [False, True])
async def test_positions_payload_carries_the_same_key_as_the_plan(masked):
    from backend.api.routes import positions_helpers as ph
    resp = _positions_response(A1, A2)
    with patch.object(ph, "resolve_role_from_connection", return_value="admin"), \
            patch.object(ph, "should_mask_accounts", return_value=masked):
        out = await ph.apply_scope_and_mask(resp, object())
    leg = _plan(_classified(_opt("CE", 1, 95000)))["legs"][0]
    assert out.rows[0].leg_key == leg["leg_key"] == leg["id"]
    assert [r.leg_key for r in resp.rows] == ["", ""]                    # cached response not mutated
    assert out.rows[0].account == (mask_account(A1) if masked else A1)
    assert out.rows[0].leg_key.split("|")[0] == mask_account(A1)         # set before the mask
    assert "leg_key" in msgspec.to_builtins(out.rows[0])


# ---- pairs recorded by the netting ----------------------------------------

def test_characterise_netting_result_is_unchanged_by_the_recording():
    long_deep, short_itm = _opt("CE", 2, 90000), _opt("CE", -3, 95000)
    _classified(long_deep, short_itm)
    assert (long_deep.residual_qty, short_itm.residual_qty) == (0, -1)
    assert short_itm.needs_close and not long_deep.needs_close


def test_pairs_and_netted_quantities_are_recorded():
    long_deep, short_itm, lone = _opt("CE", 2, 90000), _opt("CE", -3, 95000), _opt("PE", -1, 80000)
    _classified(long_deep, short_itm, lone)
    assert pairs.group_of(long_deep) is pairs.group_of(short_itm) and pairs.group_of(lone) is None
    assert (pairs.netted_qty(long_deep), pairs.netted_qty(short_itm)) == (2, -2)


def test_a_future_offset_is_recorded_with_the_quantity_it_offsets():
    opt = _opt("CE", 2, 90000)
    fut = FuturePosition(account=A1, tradingsymbol="GOLD27FEBFUT", underlying="GOLD",
                         quantity=-5, product="NRML")
    opt.moneyness = "ITM"
    _engine()._net_commodity_group([opt], [fut])
    assert opt.residual_qty == 0 and pairs.netted_qty(fut) == -2 and pairs.is_future(fut)
    plan = _plan([opt])
    legs = _by_symbol(plan)
    assert legs["GOLD27FEBFUT"]["option_type"] == "FUT" and legs["GOLD27FEBFUT"]["qty"] == -2
    assert legs["GOLD27FEBFUT"]["position_qty"] == -5 and legs["GOLD27FEBFUT"]["residual_qty"] == 0
    assert plan["pairs"] == [{"pair_id": "MCX-N1", "kind": "opt_fut",
                              "legs": sorted(leg["id"] for leg in plan["legs"])}]


def test_recording_never_raises():
    pairs.note_pair(object(), None, {}, {})
    pairs.note_pair(1, 2, None, None)        # ints take no attributes; dicts are None


# ---- the plan --------------------------------------------------------------

def test_mcx_plan_carries_every_field_the_grid_shows():
    legs = _classified(_opt("CE", 2, 90000), _opt("CE", -3, 95000), _opt("PE", -1, 80000),
                       _opt("CE", -1, 100300))
    plan = _plan(legs, rows=[_row(4, "GOLD26DEC95000CE", "HELD"), _row(9, "GOLD26DEC95000CE", "OPEN")],
                 lot_of=lambda s: 1)
    by = _by_symbol(plan)
    short = by["GOLD26DEC95000CE"]
    assert short["pair_id"] == "MCX-N1" == by["GOLD26DEC90000CE"]["pair_id"]
    assert (short["qty"], short["residual_qty"], short["needs_close"]) == (-3, -1, True)
    assert short["moneyness"] == "ITM" and short["depth_pct"] == pytest.approx(5.263, abs=0.001)
    assert "residual qty -1" in short["reason"] and short["reason_code"] == "ITM"
    assert (short["order_status"], short["order_id"]) == ("OPEN", 9)          # newest row
    netted = by["GOLD26DEC90000CE"]
    assert (netted["residual_qty"], netted["needs_close"], netted["reason_code"]) == (0, False, "netted")
    assert netted["reason"] == cp.NETTED_REASON and netted["order_status"] is None
    buf = by["GOLD26DEC100300CE"]
    assert buf["moneyness"] == "ITM+buffer" and buf["needs_close"] and buf["residual_qty"] == -1
    assert buf["pair_id"] is None and buf["reason_code"] == "ITM+buffer"
    otm = by["GOLD26DEC80000PE"]
    assert (otm["moneyness"], otm["needs_close"], otm["residual_qty"]) == ("OTM", False, 0)
    assert otm["reason"] == "OTM: no close needed" and otm["lots"] == -1
    assert plan["minutes_to_close"] == 70.0 and plan["close_utc"] == CLOSE.isoformat()
    assert plan["status"] == "ok"
    required = {"id", "leg_key", "account", "symbol", "product", "option_type", "strike", "underlying",
                "expiry", "qty", "lots", "moneyness", "depth_pct", "pair_id", "residual_qty",
                "needs_close", "reason", "reason_code", "order_status", "order_id"}
    assert all(required <= set(leg) for leg in plan["legs"])


def test_nfo_is_never_netted_and_closes_the_whole_leg():
    legs = _classified(_opt("CE", 150, 23000, "NFO", "NIFTY", spot=24000.0),
                       _opt("CE", -150, 23500, "NFO", "NIFTY", spot=24000.0))
    plan = _plan(legs, "NFO")
    assert plan["pairs"] == [] and all(leg["pair_id"] is None for leg in plan["legs"])
    assert sorted(leg["residual_qty"] for leg in plan["legs"]) == [-150, 150]
    assert _plan(legs, "MCX")["legs"] == []


def test_unknown_moneyness_is_surfaced_not_called_safe():
    leg = _classified(_opt("CE", -1, 95000, spot=0.0))[0]
    out = _plan([leg])["legs"][0]
    assert (out["moneyness"], out["reason_code"], out["depth_pct"]) == ("UNKNOWN", "UNKNOWN", None)
    assert out["reason"] == cp.UNKNOWN_REASON


def test_two_accounts_with_the_same_symbol_get_two_keys_and_their_own_status():
    legs = _classified(_opt("CE", -1, 95000, acct=A1), _opt("CE", -1, 95000, acct=A2))
    plan = _plan(legs, rows=[_row(1, "GOLD26DEC95000CE", "FILLED", acct=A2)])
    assert len({leg["leg_key"] for leg in plan["legs"]}) == 2
    by_acct = {leg[cp.REAL_ACCOUNT]: leg for leg in plan["legs"]}
    assert by_acct[A1]["order_status"] is None and by_acct[A2]["order_status"] == "FILLED"


def test_operator_cancelled_hold_has_its_own_status():
    from backend.api.algo.expiry_operator_cancel import OPERATOR_CANCEL_MARK
    rows = [_row(1, "S", "CANCELLED", detail=f"x {OPERATOR_CANCEL_MARK}", broker_order_id=""),
            _row(2, "T", "CANCELLED", detail="broker cancelled")]
    got = cp.order_statuses(rows)
    assert got[(A1, "S")] == (cp.OPERATOR_CANCELLED, 1) and got[(A1, "T")] == ("CANCELLED", 2)


# ---- build + present -------------------------------------------------------

async def _built(scan, fetch_rows=None):
    return await cp.build_plan(NOW, scan=scan, fetch_rows=fetch_rows or AsyncMock(return_value=[]),
                               close_resolver=lambda e, d: CLOSE)


@pytest.mark.asyncio
async def test_build_plan_covers_both_exchanges_and_hides_nothing_on_failure():
    legs = _classified(_opt("CE", -1, 95000))
    engine = SimpleNamespace(_instruments_cache={"MCX": [{"tradingsymbol": legs[0].tradingsymbol,
                                                          "lot_size": 1}]}, _position_frames=[])
    plan = await _built(AsyncMock(return_value=(engine, legs)))
    assert [ex["exchange"] for ex in plan["exchanges"]] == ["MCX", "NFO"]
    assert plan["exchanges"][0]["legs"][0]["lots"] == -1 and plan["exchanges"][1]["legs"] == []
    failed = await _built(AsyncMock(side_effect=RuntimeError("broker down")))
    assert {ex["status"] for ex in failed["exchanges"]} == {"unavailable"}
    assert "not known" in failed["exchanges"][0]["note"]
    no_rows = await _built(AsyncMock(return_value=(engine, legs)),
                           AsyncMock(side_effect=RuntimeError("db")))
    assert "Order status not known" in no_rows["exchanges"][0]["note"]


@pytest.mark.asyncio
async def test_a_substitute_position_frame_marks_the_plan_degraded():
    frame = SimpleNamespace(attrs={"account": A1, "stale": True})
    engine = SimpleNamespace(_instruments_cache={}, _position_frames=[frame])
    plan = await _built(AsyncMock(return_value=(engine, [])))
    assert plan["exchanges"][0]["status"] == "degraded" and A1 not in plan["exchanges"][0]["note"]


@pytest.mark.asyncio
async def test_present_filters_exchange_and_accounts_and_strips_the_real_account():
    legs = _classified(_opt("CE", 2, 90000, acct=A1), _opt("CE", -3, 95000, acct=A1),
                       _opt("CE", -1, 95000, acct=A2))
    engine = SimpleNamespace(_instruments_cache={}, _position_frames=[])
    plan = await _built(AsyncMock(return_value=(engine, legs)))
    everyone = cp.present(plan, "ALL")
    assert A1 not in str(everyone) and A2 not in str(everyone)
    assert len(everyone["exchanges"][0]["legs"]) == 3 and len(everyone["exchanges"]) == 2
    only_a2 = cp.present(plan, "mcx", [A2.lower()])
    assert [ex["exchange"] for ex in only_a2["exchanges"]] == ["MCX"]
    assert [leg["account"] for leg in only_a2["exchanges"][0]["legs"]] == [mask_account(A2)]
    assert only_a2["exchanges"][0]["pairs"] == []                       # A1's pair is not shown
    assert len(plan["exchanges"][0]["legs"]) == 3                       # cached plan untouched
    assert cp.exchanges_for("nse") == ("NFO",)
    with pytest.raises(ValueError):
        cp.exchanges_for("CDS")


# ---- route -----------------------------------------------------------------

@pytest.mark.asyncio
async def test_route_serves_the_plan_and_scopes_a_trader():
    from litestar.exceptions import HTTPException
    from backend.api.routes import expiry as route
    plan = {"generated_at": "t", "exchanges": [
        {"exchange": "MCX", "pairs": [], "legs": [{"id": "a", cp.REAL_ACCOUNT: A1},
                                                 {"id": "b", cp.REAL_ACCOUNT: A2}]}]}
    handler = route.ExpiryController.close_plan.fn
    with patch.object(route, "get_or_fetch", AsyncMock(return_value=plan)) as cache, \
            patch.object(route, "_allowed_accounts", AsyncMock(return_value=[A2])):
        out = await handler(None, request=object(), exchange="MCX")
        assert [leg["id"] for leg in out["exchanges"][0]["legs"]] == ["b"]
        assert cache.await_args.args[:2] == (route.PLAN_CACHE_KEY, cp.build_plan)
        with pytest.raises(HTTPException) as bad:
            await handler(None, request=object(), exchange="CDS")
        assert bad.value.status_code == 400
    assert route.ExpiryController.path == "/api/expiry"
    assert "cap_guard__view_all_books" in [g.__name__ for g in route.ExpiryController.guards]
    app_src = (BACKEND / "api" / "app.py").read_text()
    assert app_src.count("ExpiryController") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("role,expect", [("admin", None), ("demo", None), ("trader", [A2])])
async def test_only_a_trader_is_narrowed(role, expect):
    from backend.api.routes import expiry as route
    with patch("backend.api.rbac.resolve_role_from_connection", return_value=role), \
            patch("backend.api.rbac.user_scope_for_connection", AsyncMock(return_value=([A2], []))):
        assert await route._allowed_accounts(object()) == expect


# ---- SSOT guard ------------------------------------------------------------

def _sources():
    return {p.relative_to(BACKEND).as_posix(): p.read_text()
            for p in BACKEND.rglob("*.py") if "/tests/" not in p.as_posix()}


# Shrink-only. A file here spells the rule for a reason that predates the
# plan; a NEW file must use the classifier / the plan instead.
_LADDER_OWNERS = {"api/algo/expiry.py", "api/algo/expiry_itm_buffer.py"}
_LABEL_READERS = {"api/algo/agent_engine_rich_alert.py", "shared/helpers/expiry_seeds.py"}
_NET_GROUP_OWNERS = {"api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py",
                     "api/background_tasks/perf_refresh.py"}


def test_one_moneyness_ladder_one_netting_one_leg_key():
    src = _sources()
    hits = lambda pat: {f for f, text in src.items() if re.search(pat, text)}  # noqa: E731
    assert hits(r"classify_diff_pct\(|_net_commodity_group\(|_exp_net_one_pair\(") <= _LADDER_OWNERS
    assert hits(r"def \w*classify_moneyness\w*\(|def \w*net_commodity\w*\(") <= {"api/algo/expiry.py"}
    assert hits(r"ITM\+buffer") <= _LADDER_OWNERS | _LABEL_READERS | {"api/algo/expiry_close_plan.py",
                                                                    "api/routes/expiry.py"}
    assert hits(r"compute_mcx_ce_pe_net_groups\(") <= _NET_GROUP_OWNERS
    assert hits(r"def leg_key\(") == {"api/helpers/leg_key.py"}
    assert hits(r"note_pair\(") == {"api/algo/expiry.py", "api/algo/expiry_net_pairs.py"}


def test_every_consumer_reads_the_one_classifier():
    assert "self.classify_prepared(expiring, all_futs)" in inspect.getsource(ExpiryEngine.scan_positions)
    assert "engine.classify_prepared(" in inspect.getsource(expiry.classify_from_context)
    scope = (BACKEND / "api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py").read_text()
    assert "classify_from_context(" in scope
    plan_src = inspect.getsource(cp)
    assert "engine.scan_positions" in plan_src
    for own_rule in ("underlying_ltp", "CLOSE_MONEYNESS", "_ntm_buffer", "buffer_pct_for"):
        assert own_rule not in plan_src, own_rule            # the plan presents, never decides
    assert "p.needs_close" in plan_src and "p.moneyness" in plan_src


def test_the_browser_has_no_netting_copy():
    front = BACKEND.parent / "frontend" / "src"
    if not front.is_dir():
        return
    found = [p.name for p in front.rglob("*") if p.suffix in (".js", ".svelte")
             and "__tests__" not in p.as_posix() and re.search(r"\bfunction netMcxGroup\b", p.read_text())]
    assert found == []
