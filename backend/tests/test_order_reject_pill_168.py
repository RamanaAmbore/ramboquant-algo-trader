"""#168: a ticket the broker refuses (margin) must leave the AlgoOrder row
REJECTED, not OPEN, and tell open screens. Synthetic data only."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.api.algo.chase as chase
from backend.api.routes import orders_helpers as oh
from backend.api.routes import orders_row_notify as orn
from backend.brokers.errors import (BrokerError, BrokerNetworkError,
                                    BrokerOrderError, BrokerRateLimitError)

_MARGIN = "Insufficient funds. Required margin is 100.00"


def _row(**kw):
    base = dict(id=7, status="OPEN", broker_order_id=None, detail="seed", account="ZZ0000",
                symbol="GOLDM00X", exchange="MCX", transaction_type="SELL", quantity=10,
                agent_id=None, target_pct=None, target_abs=None, parent_order_id=None,
                product="NRML", mode="live", filled_quantity=0, intent=None, attempts=0)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def _no_real_order_book():
    with patch("backend.api.routes.orders_no_id_guard.find_order_id_by_tag",
               AsyncMock(return_value=(True, None))):
        yield


def _session(row):
    res = MagicMock()
    res.scalar_one_or_none.return_value = row
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=res)
    return s


async def _start(fake_chase):
    with patch("backend.api.algo.chase.chase_order", new=fake_chase):
        await oh._start_live_chase(
            account="ZZ0000", symbol="GOLDM00X", exchange="MCX",
            transaction_type="SELL", quantity=10, aggressiveness="low",
            algo_order_id=7)


@pytest.mark.asyncio
async def test_margin_refusal_finishes_terminal_write_before_the_ticket_fails():
    """Real error handler, real emit order: the REJECTED write suspends on the
    DB and must not be cancelled by the ticket-side give-up."""
    written = []

    async def _slow_terminal(*a, **kw):
        await asyncio.sleep(0.05)
        written.append(a[1])

    async def _fake_chase(account, symbol, transaction_type, quantity, cfg,
                          on_event=None, algo_order_id=None):
        abort, _ = await chase._ch_handle_attempt_error(
            BrokerError(_MARGIN), consecutive_errors=0, attempt=1,
            symbol=symbol, account=account, transaction_type=transaction_type,
            quantity=quantity, current_order_id=None, cfg=cfg,
            result=chase.ChaseResult(), emit=on_event, algo_order_id=algo_order_id)
        return abort

    with patch.object(chase, "_emit_chase_terminal", _slow_terminal), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert"):
        with pytest.raises(RuntimeError, match="Insufficient funds"):
            await _start(_fake_chase)
    assert written == ["chase_failed"]


@pytest.mark.asyncio
async def test_recoverable_first_error_still_cancels_the_chase():
    cancelled = []

    async def _fake_chase(*a, on_event=None, **kw):
        on_event("error", {"error": "network blip"})
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    with pytest.raises(RuntimeError, match="network blip"):
        await _start(_fake_chase)
    await asyncio.sleep(0)
    assert cancelled == [True]


@pytest.mark.asyncio
async def test_chase_terminal_reject_broadcasts_after_commit():
    row = _row()
    s = _session(row)
    seen = []
    s.commit = AsyncMock(side_effect=lambda: seen.append("commit"))
    with patch.object(chase, "_async_session", return_value=s), \
         patch("backend.api.routes.ws.broadcast",
               side_effect=lambda m: seen.append(json.loads(m)["event"])):
        await chase._chase_terminal_update_db(7, "", "chase_failed", 1, None, _MARGIN)
    assert row.status == "REJECTED"
    assert seen == ["commit", "order_update", "book_changed"]


async def _settle(exc, row):
    from backend.api.routes.orders_row_notify import reject_refused_row
    sent = []
    with patch("backend.api.database.async_session", return_value=_session(row)), \
         patch("backend.api.routes.ws.broadcast", side_effect=sent.append):
        await reject_refused_row(row.id, exc)
    return sent


@pytest.mark.asyncio
async def test_direct_place_refusal_rejects_the_row_and_notifies():
    row = _row()
    sent = await _settle(BrokerError(_MARGIN), row)
    assert row.status == "REJECTED" and "Insufficient funds" in row.detail
    assert [json.loads(m)["status"] for m in sent if "order_update" in m] == ["REJECTED"]


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [
    TimeoutError("read timed out"),
    BrokerNetworkError("gateway 502 from risk service"),
    oh.ChaseConfirmTimeout("chase confirm timed out"),
    RuntimeError("something odd"),
])
async def test_unknown_broker_fate_is_never_written_rejected(exc):
    row = _row()
    assert await _settle(exc, row) == []
    assert row.status == "OPEN"


@pytest.mark.asyncio
@pytest.mark.parametrize("kw", [{"broker_order_id": "1" * 19}, {"status": "CANCEL_FAILED"}])
async def test_row_with_an_id_or_already_moved_is_left_alone(kw):
    row = _row(**kw)
    before = row.status
    assert await _settle(BrokerError(_MARGIN), row) == []
    assert row.status == before


@pytest.mark.asyncio
async def test_direct_ticket_path_settles_the_row():
    from backend.api.routes import orders_place as op
    data = SimpleNamespace(order_type="MARKET", exchange="MCX")
    settle = AsyncMock()
    with patch.object(op, "_opp_live_check_mode_gates", AsyncMock(return_value="k")), \
         patch.object(op, "_ticket_run_preflight", AsyncMock(return_value={"ok": True})), \
         patch.object(op, "_ticket_check_mcx_size_cap"), \
         patch.object(op, "_ticket_persist_live_algo_order", AsyncMock(return_value=7)), \
         patch.object(op, "_ticket_place_or_chase_live",
                      AsyncMock(side_effect=BrokerError(_MARGIN))), \
         patch.object(op, "_ticket_handle_live_place_error", AsyncMock()), \
         patch("backend.api.routes.orders_row_notify.reject_refused_row", settle):
        await op._ticket_place_live(data, None, "ZZ0000", "GOLDM00X", "SELL", 10, 10)
    assert settle.await_args.args[0] == 7


@pytest.mark.asyncio
async def test_failed_basket_leg_settles_its_pre_persisted_row():
    from backend.api.routes.orders_basket import basket_order_handler
    from backend.api.schemas import BasketGroup, BasketLeg, BasketOrderRequest
    from backend.tests import test_orders_basket_chase as bt

    async def _lots(exch, sym):
        return 75

    broker = MagicMock()
    broker.translate_qty = MagicMock(side_effect=lambda e, q, ls: q)
    broker.basket_order_margins = MagicMock(return_value=[])
    broker.place_order = MagicMock(side_effect=BrokerError(_MARGIN))
    leg = BasketLeg(tradingsymbol="NIFTY25APRFUT", exchange="NFO", transaction_type="BUY",
                    quantity=1, order_type="MARKET", price=None, chase=False)
    data = BasketOrderRequest(groups=[BasketGroup(account="TEST001", legs=[leg])])
    factory, _ = bt._session_mock(assigned_id=42)
    settle = AsyncMock()
    positions = bt.pd.DataFrame(columns=["tradingsymbol", "quantity", "exchange", "account"])
    request = MagicMock()
    request.state = SimpleNamespace(is_demo=False)
    patches = bt._common_patches(broker, positions, _lots, session_factory=factory) + [
        patch("backend.api.routes.orders_row_notify.reject_refused_row", settle)]
    result = await bt._run_with_patches(patches, lambda: basket_order_handler(data, request))
    assert result.groups[0].results[0].status == "error"
    assert settle.await_args.args[0] == 42


@pytest.mark.asyncio
async def test_rejected_row_without_an_id_adopts_the_brokers_by_tag():
    from backend.api.routes import orders_row_notify as orn
    row = _row(status="REJECTED")
    lookup = AsyncMock(return_value=(True, "1" * 19))
    spawned = []
    with patch("backend.api.routes.orders_no_id_guard.find_order_id_by_tag", lookup), \
         patch("backend.api.database.async_session", return_value=_session(row)), \
         patch.object(orn, "spawn_retained", side_effect=spawned.append), \
         patch("backend.api.routes.ws.broadcast"):
        orn.notify_row_closed(row)
        for coro in spawned:
            await coro
    assert row.broker_order_id == "1" * 19
    assert row.status == "REJECTED"
    assert lookup.await_args.args[0].id == 7


@pytest.mark.parametrize("kw", [{"status": "CANCEL_FAILED"},
                                {"status": "REJECTED", "broker_order_id": "B1"}])
def test_no_id_lookup_only_for_an_idless_rejected_row(kw):
    from backend.api.routes import orders_row_notify as orn
    with patch.object(orn, "spawn_retained") as spawn, \
         patch("backend.api.routes.ws.broadcast"):
        orn.notify_row_closed(_row(**kw))
    spawn.assert_not_called()


# ── bare "Insufficient funds" wording is a refusal too ───────────────
_BARE = "Insufficient funds"


@pytest.mark.parametrize("exc", [Exception(_BARE), BrokerError(_BARE), BrokerOrderError(_BARE)])
def test_bare_insufficient_funds_is_a_definitive_refusal(exc):
    assert orn._is_definitive_refusal(exc) is True
    assert chase._ch_rejection_is_recoverable(f"{_BARE} at this price") is False


@pytest.mark.parametrize("exc", [
    TimeoutError(_BARE), BrokerNetworkError(_BARE), BrokerRateLimitError(_BARE),
    ConnectionError("connection reset"), RuntimeError("unexpected response"),
])
def test_timeouts_network_and_unclassified_errors_are_not_refusals(exc):
    assert orn._is_definitive_refusal(exc) is False


@pytest.mark.asyncio
async def test_bare_insufficient_funds_marks_the_open_row_rejected():
    row = _row()
    with patch("backend.api.database.async_session", return_value=_session(row)), \
         patch.object(orn, "notify_row_closed") as notify:
        await orn.reject_refused_row(7, BrokerOrderError(f"ZZ0000.place_order failed: {_BARE}"))
    assert row.status == "REJECTED"
    notify.assert_called_once_with(row)
