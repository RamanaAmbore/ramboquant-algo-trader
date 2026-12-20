"""A1 (LOT_SIZE_UNKNOWN never hard-blocks a close; lot-1 roots derived from
instruments overrides; lot_size_hint ignored) and A3 (orders_basket per-leg
`unlisted` / `expect_lot_size` rejections + `_bk_log_request`)."""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.schemas import BasketGroup, BasketLeg, BasketOrderRequest
from backend.shared.helpers import utils as utils_mod
from backend.shared.helpers.utils import mask_account, register_accounts

_ACCT = "ZG0790"


def _lot(v):
    return patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=v))


# ── A1: preflight ───────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_close_with_unknown_lot_is_warning_only():
    from backend.api.algo.actions_preflight import _preflight_validate_lots
    from backend.api.algo import actions_preflight as ap
    with _lot(0), patch.object(ap.logger, "warning") as warn:
        blockers, hard = await _preflight_validate_lots("NFO", "FAKE26DECFUT", 75, True)
    assert blockers == [] and hard is False
    assert "LOT_SIZE_UNKNOWN" in warn.call_args[0][0]


@pytest.mark.asyncio
async def test_open_with_unknown_lot_still_hard_stops():
    from backend.api.algo.actions_preflight import _preflight_validate_lots
    with _lot(0):
        blockers, hard = await _preflight_validate_lots("NFO", "FAKE26DECFUT", 75, False)
    assert hard and blockers[0]["code"] == "LOT_SIZE_UNKNOWN"


def test_lot1_roots_derived_from_overrides():
    from backend.api.algo.actions_preflight import _LOT1_COMMODITY_ROOTS
    from backend.api.routes.instruments import _MCX_LOT_OVERRIDES
    expect = {k for k, v in _MCX_LOT_OVERRIDES.items() if v == 1 and " " not in k}
    assert set(_LOT1_COMMODITY_ROOTS) == expect
    for r in ("GOLDPETAL", "SILVERMIC", "ALUMINI", "ZINCMINI", "GOLDTEN",
              "SILVER100", "MCXBULLDEX"):
        assert r in _LOT1_COMMODITY_ROOTS


@pytest.mark.asyncio
async def test_alumini_not_blocked_when_lot_unresolved():
    from backend.api.algo.actions_preflight import _preflight_validate_lots
    with _lot(0):
        blockers, hard = await _preflight_validate_lots("MCX", "ALUMINI26DECFUT", 5, True)
        assert not blockers and not hard
        blockers, hard = await _preflight_validate_lots("MCX", "ALUMINI26DECFUT", 5, False)
        assert not blockers and not hard


# ── A1: lot_size_hint is ignored ────────────────────────────────────────
@pytest.mark.asyncio
async def test_lot_size_hint_ignored_unresolved_is_503():
    from backend.api.routes import orders_place
    data = SimpleNamespace(side="BUY", lot_size_hint=75, expect_lot_size=None)
    with _lot(0), patch("backend.brokers.adapters.kite.instrument_listing_status",
                        AsyncMock(return_value="unknown")):
        with pytest.raises(HTTPException) as e:
            await orders_place._resolve_fno_qty(data, "NFO", "NIFTY26DECFUT", 1)
    assert e.value.status_code == 503


# ── A3: basket per-leg guards ───────────────────────────────────────────
@pytest.fixture(autouse=True)
def _registry():
    saved = dict(utils_mod._REGISTRY)
    register_accounts([_ACCT])
    yield
    utils_mod._REGISTRY = saved


def _req():
    r = MagicMock()
    r.state = SimpleNamespace(is_demo=False)
    return r


def _leg(sym, **kw):
    return BasketLeg(tradingsymbol=sym, exchange="NFO", transaction_type="BUY",
                     quantity=1, order_type="LIMIT", price=100.0, **kw)


async def _run_basket(legs, lots, statuses):
    from backend.api.routes.orders_basket import basket_order_handler
    data = BasketOrderRequest(groups=[BasketGroup(account=_ACCT, legs=legs)])

    async def _lot_fn(exch, sym):
        return lots[sym]

    async def _status_fn(exch, sym):
        return statuses[sym]

    pf = AsyncMock(side_effect=RuntimeError("stop-after-guards"))
    with patch("backend.brokers.registry._loaded_accounts", return_value=[_ACCT]), \
         patch("backend.api.routes.orders_basket._resolve_target_pct", return_value=0.0), \
         patch("backend.api.algo.actions.run_preflight", new=pf), \
         patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=True), \
         patch("backend.api.algo.agent_engine._build_now_ctx", return_value=MagicMock()), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.shared.helpers.settings.get_bool", return_value=False), \
         patch("backend.brokers.adapters.kite.get_lot_size", side_effect=_lot_fn), \
         patch("backend.brokers.adapters.kite.instrument_listing_status", side_effect=_status_fn):
        res = await basket_order_handler(data, _req())
    return res.groups[0].results, pf


@pytest.mark.asyncio
async def test_basket_unlisted_leg_errors_others_proceed():
    results, pf = await _run_basket(
        [_leg("FAKE26DECFUT"), _leg("NIFTY26DECFUT")],
        {"FAKE26DECFUT": 0, "NIFTY26DECFUT": 75},
        {"FAKE26DECFUT": "unlisted", "NIFTY26DECFUT": "listed"})
    assert results[0].status == "error" and "unknown instrument" in results[0].error
    assert pf.await_count == 1  # second leg went on to preflight


@pytest.mark.asyncio
async def test_basket_expect_lot_size_mismatch_per_leg_error():
    results, pf = await _run_basket(
        [_leg("NIFTY26DECFUT", expect_lot_size=50)],
        {"NIFTY26DECFUT": 75}, {"NIFTY26DECFUT": "listed"})
    assert results[0].status == "error" and "lot size mismatch" in results[0].error
    assert pf.await_count == 0


@pytest.mark.asyncio
async def test_basket_expect_lot_size_match_passes_guard():
    results, pf = await _run_basket(
        [_leg("NIFTY26DECFUT", expect_lot_size=75)],
        {"NIFTY26DECFUT": 75}, {"NIFTY26DECFUT": "listed"})
    assert pf.await_count == 1
    assert "lot size mismatch" not in (results[0].error or "")


def test_bk_log_request_masks_account(caplog):
    from backend.api.routes import orders_basket as ob
    data = BasketOrderRequest(groups=[BasketGroup(account=_ACCT, legs=[_leg("NIFTY26DECFUT", expect_lot_size=75)])])
    with patch.object(ob.logger, "info") as info:
        ob._bk_log_request(data, SimpleNamespace(scope={"state": {"request_id": "r1"}}))
    args = info.call_args[0]
    text = args[0] % args[1:]
    assert _ACCT not in text and mask_account(_ACCT) in text and "exp_lot=75" in text


def test_bk_log_request_never_raises():
    from backend.api.routes import orders_basket as ob
    ob._bk_log_request(None, None)
