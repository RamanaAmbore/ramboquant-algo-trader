"""#169: a basket leg that timed out but reached the broker must never be
marked REJECTED. Synthetic data only, no broker calls."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.routes import orders_basket
from backend.api.routes import orders_no_id_guard as g
from backend.api.routes import orders_row_notify as n
from backend.api.schemas import BasketGroup, BasketLeg, BasketOrderRequest
from backend.tests.test_orders_basket_chase import (  # noqa: F401 - fixtures
    _common_patches, _run_with_patches, _session_mock, mock_broker, mock_lot_sizes,
    mock_positions_df, mock_request)


def _row(**kw):
    base = dict(id=7, account="ZZ0000", symbol="X", transaction_type="BUY",
                basket_tag="rb-bk-aaaaaaaaaaaa", created_at=datetime.now(timezone.utc))
    base.update(kw)
    return SimpleNamespace(**base)


def _order(tag, **kw):
    base = dict(order_id="B1", tag=tag, tradingsymbol="X", transaction_type="BUY")
    base.update(kw)
    return SimpleNamespace(**base)


async def _lookup(row, rows, broker_id="zerodha_kite", stale=(), open_=True, broker=None):
    resp = SimpleNamespace(rows=rows, stale_accounts=list(stale))
    loaded = broker or (lambda: [SimpleNamespace(account="ZZ0000", broker_id=broker_id)])
    with patch.object(g, "_fetch_book", AsyncMock(return_value=resp)), \
         patch("backend.api.algo.chase_recovery_guard._known_broker_id",
               side_effect=lambda a: next(
                   (b.broker_id for b in loaded() if b.account == a), None)), \
         patch("backend.api.background.is_any_segment_open_cached", return_value=open_):
        return await g.find_order_id_by_tag(row)


@pytest.mark.asyncio
async def test_timed_out_non_chase_leg_is_tagged_with_its_row_id_and_stays_open(
        mock_request, mock_lot_sizes, mock_positions_df, mock_broker):
    mock_broker.place_order = MagicMock(side_effect=TimeoutError("read timed out"))
    session_factory, sess = _session_mock(assigned_id=99)
    request = BasketOrderRequest(groups=[BasketGroup(account="TEST001", legs=[BasketLeg(
        tradingsymbol="NIFTY25APRFUT", exchange="NFO", transaction_type="BUY",
        quantity=1, order_type="MARKET", price=None)])])
    patches = _common_patches(mock_broker, mock_positions_df("TEST001", []),
                              mock_lot_sizes, session_factory=session_factory)

    result = await _run_with_patches(
        patches, lambda: orders_basket.basket_order_handler(request, mock_request))

    assert result.groups[0].results[0].status == "error"
    assert mock_broker.place_order.call_args.kwargs["tag"] == "rq-99"
    row = sess.add.call_args.args[0]
    assert row.status == "OPEN" and not row.broker_order_id
    assert row.next_attempt_at is None   # not chased, so recovery must not chase it (#224)
    assert sess.add.call_count == 1 and sess.commit.await_count == 1  # no REJECTED write


@pytest.mark.asyncio
async def test_kite_live_book_without_the_tag_is_proof_of_absence():
    assert await _lookup(_row(), []) == (True, None)


@pytest.mark.asyncio
async def test_pre_fix_basket_tag_is_unknown_never_adopted():
    assert await _lookup(_row(), [_order("rb-bk-aaaaaaaaaaaa")]) == (False, None)


@pytest.mark.asyncio
async def test_row_tag_wins_over_basket_tag():
    rows = [_order("rb-bk-aaaaaaaaaaaa"), _order("rq-7", order_id="B2")]
    assert await _lookup(_row(), rows) == (True, "B2")


@pytest.mark.asyncio
@pytest.mark.parametrize("broker_id", ["dhan", "groww"])
async def test_broker_whose_book_has_no_tag_never_proves_absence(broker_id):
    assert await _lookup(_row(), [], broker_id=broker_id) == (False, None)


@pytest.mark.asyncio
async def test_unknown_account_stale_account_and_closed_hours_are_unknown():
    def _missing():
        raise KeyError("x")
    from backend.shared.helpers.utils import mask_account
    assert await _lookup(_row(), [], broker=_missing) == (False, None)
    assert await _lookup(_row(), [], broker=lambda: []) == (False, None)
    assert await _lookup(_row(account="ZZ9999"), []) == (False, None)
    assert await _lookup(_row(), [], stale=[mask_account("ZZ0000")]) == (False, None)
    assert await _lookup(_row(), [], open_=False) == (False, None)


@pytest.mark.asyncio
async def test_row_from_an_earlier_day_is_unknown():
    old = datetime.now(timezone.utc) - timedelta(days=2)
    assert await _lookup(_row(created_at=old), []) == (False, None)


class ReadTimeout(Exception):
    pass


@pytest.mark.parametrize("exc", [
    TimeoutError(),
    ConnectionError("reset"),
    ReadTimeout("HTTPSConnectionPool: Read timed out."),
    RuntimeError("chase confirm timed out after 15s"),
    RuntimeError("conn_service unreachable for ZZ0000.place_order: risk"),
    ValueError("something unexpected"),
])
def test_timeouts_and_unknown_errors_are_not_refusals(exc):
    assert n._is_definitive_refusal(exc) is False


def test_margin_refusal_is_still_a_refusal():
    assert n._is_definitive_refusal(RuntimeError("Insufficient funds. Required margin")) is True


@pytest.mark.asyncio
async def test_timed_out_take_profit_order_is_found_under_its_own_row_id():
    """The TP row's id is what the no-id guard searches; a tag naming the parent
    made a TP order that reached the broker look absent, so REJECTED."""
    from backend.api.routes import orders_place as op
    placed = []

    def _place(**kw):
        placed.append(kw)
        raise TimeoutError("read timed out")

    broker = SimpleNamespace(place_order=_place, translate_qty=lambda e, q, ls: q)
    with patch("backend.api.routes.orders_helpers._broker_for", lambda a: broker), \
         patch("backend.shared.order_limits.get_bool_fresh",
               AsyncMock(return_value=False), create=True), \
         patch("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=False)), \
         patch("backend.brokers.broker_apis.get_lot_size", AsyncMock(return_value=1), create=True):
        outcome = await op._opp_arm_tp_live_place(
            tp_id=11, parent_row_id=3, parent_account="ZZ0000", parent_symbol="X",
            parent_exchange="NSE", tp_side="BUY", qty=1, tp_price=10.0, parent_product="CNC")

    assert outcome == "failed" and len(placed) == 1
    assert await _lookup(_row(id=11), [_order(placed[0]["tag"])]) == (True, "B1")


@pytest.mark.asyncio
async def test_basket_leg_notes_the_position_before_placing(
        monkeypatch, mock_request, mock_lot_sizes, mock_positions_df, mock_broker):
    from backend.api.algo import fill_baseline
    order: list[str] = []

    async def _note(account, *symbols):
        order.append(f"note {len(symbols)}")

    monkeypatch.setattr(fill_baseline, "note_before_order", _note)
    mock_broker.place_order = MagicMock(side_effect=lambda **kw: order.append("place") or "B1")
    session_factory, _ = _session_mock(assigned_id=99)
    request = BasketOrderRequest(groups=[BasketGroup(account="TEST001", legs=[BasketLeg(
        tradingsymbol=s, exchange="NFO", transaction_type="BUY",
        quantity=1, order_type="MARKET", price=None)
        for s in ("NIFTY25APRFUT", "NIFTY25APRFUT")])])
    patches = _common_patches(mock_broker, mock_positions_df("TEST001", []),
                              mock_lot_sizes, session_factory=session_factory)
    await _run_with_patches(
        patches, lambda: orders_basket.basket_order_handler(request, mock_request))
    assert order == ["note 2", "place", "place"]   # one read for the group
