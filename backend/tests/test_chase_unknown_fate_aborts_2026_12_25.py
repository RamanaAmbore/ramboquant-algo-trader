"""#56 G2: chase aborts whose broker fate is unknown never write a final or
wrong status. A failed cancel after a non-recoverable error, an unconfirmed
cancel at max attempts, and a timed-out place all land as CANCEL_FAILED with
the ambiguous-abort marker; chase orders carry the row's tag."""
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.api.algo.chase as chase
from backend.api.algo.chase import ChaseConfig, ChaseResult


def _cfg(**kw):
    return ChaseConfig(interval_seconds=1, max_attempts=5, exchange="NFO", **kw)


async def _nonrec(cancel_side_effect):
    term, mark = AsyncMock(), MagicMock()
    with patch.object(chase, "_emit_chase_terminal", term), \
         patch.object(chase, "_ch_mark_ambiguous_abort", mark), \
         patch.object(chase, "_run", AsyncMock(side_effect=cancel_side_effect)), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert"):
        abort, _ = await chase._ch_handle_attempt_error(
            chase._BrokerInputError("bad"), consecutive_errors=0, attempt=1,
            symbol="S", account="A", transaction_type="BUY", quantity=50,
            current_order_id="OLD1", cfg=_cfg(), result=ChaseResult(),
            emit=MagicMock(), algo_order_id=21,
        )
    return abort, term, mark


@pytest.mark.asyncio
async def test_nonrecoverable_with_failed_cancel_is_cancel_failed():
    abort, term, mark = await _nonrec(RuntimeError("cancel blew up"))
    assert abort is not None
    assert term.await_args.args[1] == "chase_cancel_failed"
    mark.assert_called_once_with(21)


@pytest.mark.asyncio
async def test_nonrecoverable_with_clean_cancel_stays_rejected():
    abort, term, mark = await _nonrec(None)
    assert term.await_args.args[1] == "chase_failed"
    mark.assert_not_called()


async def _exhaust(confirmed):
    term, mark = AsyncMock(), MagicMock()
    with patch.object(chase, "_ch_final_cancel_and_confirm",
                      AsyncMock(return_value=(confirmed, 0, 0, 0.0))), \
         patch.object(chase, "_ch_write_order_event", AsyncMock()), \
         patch.object(chase, "_emit_chase_terminal", term), \
         patch.object(chase, "_ch_mark_ambiguous_abort", mark), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert"):
        await chase._ch_exhaust_max_attempts(
            ChaseResult(), "OLD1", _cfg(), "A", "S", "BUY", 50,
            algo_order_id=22, emit=MagicMock(),
        )
    return term, mark


@pytest.mark.asyncio
async def test_exhaustion_with_unconfirmed_cancel_is_cancel_failed():
    term, mark = await _exhaust(False)
    assert term.await_args.args[1] == "chase_cancel_failed"
    mark.assert_called_once_with(22)


@pytest.mark.asyncio
async def test_exhaustion_with_confirmed_cancel_is_unfilled():
    term, mark = await _exhaust(True)
    assert term.await_args.args[1] == "chase_unfilled"
    mark.assert_not_called()


@pytest.mark.asyncio
async def test_place_timeout_clears_the_stale_superseded_id():
    clear = AsyncMock()
    with patch.object(chase, "_ch_clear_row_broker_id", clear), \
         patch.object(chase, "_emit_chase_terminal", AsyncMock()), \
         patch.object(chase, "_ch_mark_ambiguous_abort", MagicMock()), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert"):
        await chase._ch_abort_ambiguous_place_timeout(
            ChaseResult(), "A", "S", "BUY", 50, _cfg(), 23, MagicMock(), 2)
    clear.assert_awaited_once_with(23)


@pytest.mark.asyncio
async def test_clear_row_broker_id_nulls_only_the_id():
    row = MagicMock(broker_order_id="OLD1", status="OPEN")
    res = MagicMock()
    res.scalar_one_or_none.return_value = row
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=res)
    s.commit = AsyncMock()
    with patch.object(chase, "_async_session", return_value=s):
        await chase._ch_clear_row_broker_id(23)
    assert row.broker_order_id is None
    s.commit.assert_awaited_once()


def test_cfg_tag_from_row_id():
    assert chase._ch_cfg_with_tag(_cfg(), 9).tag == "rq-9"
    assert chase._ch_cfg_with_tag(_cfg(), None).tag is None
    assert chase._ch_cfg_with_tag(replace(_cfg(), tag="keep"), 9).tag == "keep"


def test_place_order_forwards_the_tag():
    broker = MagicMock()
    broker.normalise_qty.return_value = 50
    broker.place_order.return_value = "K1"
    with patch.object(chase, "_get_broker", return_value=broker), \
         patch.object(chase, "_lot_size_sync", return_value=1):
        chase._place_order("A", "S", "BUY", 50, 10.0, _cfg(tag="rq-9"))
        assert broker.place_order.call_args.kwargs["tag"] == "rq-9"
        chase._place_order("A", "S", "BUY", 50, 10.0, _cfg())
        assert "tag" not in broker.place_order.call_args.kwargs
