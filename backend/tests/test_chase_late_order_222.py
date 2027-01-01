"""A killed row whose order cannot be found, or whose absence cannot be proven,
is alerted once and never replaced (#222)."""
import pytest

from backend.api.algo import chase_recovery_guard as guard
from backend.tests.test_chase_recovery_outside_cancel_212 import (  # noqa: F401
    GONE, OPEN, _add, _broker, _clean, _killed, _other, _row, alerts, db,
)

pytestmark = pytest.mark.asyncio


async def _stop_twice(db):
    for _ in range(2):
        await guard.stop_late_order(db, await _row(db))


def _error(alerts) -> str:
    alerts.assert_called_once()
    return alerts.call_args.kwargs["error"]


@pytest.mark.parametrize("broker_id", ["zerodha_kite", "dhan"])
async def test_a_saved_order_missing_from_the_book_is_alerted(db, alerts, broker_id):
    await _add(db, _killed(broker_order_id="B9"))
    with _broker(db, lambda: GONE, tag="rq-9", broker_id=broker_id) as (launched, cancels):
        await _stop_twice(db)
    assert launched == [] and cancels == []
    assert "B9 is not in the broker's book" in _error(alerts)


@pytest.mark.parametrize("superseded", [None, '["B1"]'], ids=["current", "replaced"])
async def test_an_untagged_ended_order_cannot_prove_nothing_rests(db, alerts, superseded):
    """Dhan: a replacement whose id was never saved carries no tag."""
    await _add(db, _killed(broker_order_id="B1", superseded_broker_order_ids_json=superseded))
    with _broker(db, lambda: GONE, tag="", broker_id="dhan",
                 book=[_other("B2", tag="")]) as (launched, cancels):
        await _stop_twice(db)
    assert launched == [] and cancels == []
    assert "cannot show" in _error(alerts)


async def test_a_tagged_ended_order_stays_quiet(db, alerts):
    await _add(db, _killed(broker_order_id="B1"))
    with _broker(db, lambda: GONE) as (launched, cancels):
        await _stop_twice(db)
    assert launched == [] and cancels == []
    alerts.assert_not_called()


async def test_a_resting_replacement_is_cancelled_and_the_missing_id_named(db, alerts):
    await _add(db, _killed(broker_order_id="B9"))
    with _broker(db, lambda: GONE, tag="rq-9", book=[_other("B2")]) as (launched, cancels):
        await guard.stop_late_order(db, await _row(db))
    assert launched == [] and cancels == ["B2"]
    error = _error(alerts)
    assert "B2" in error and "B9 is not in" in error


async def test_two_resting_orders_make_one_alert(db, alerts):
    await _add(db, _killed(broker_order_id="B1"))
    with _broker(db, lambda: OPEN, book=[_other("B2")]) as (launched, cancels):
        await guard.stop_late_order(db, await _row(db))
    assert launched == [] and cancels == ["B1", "B2"]
    error = _error(alerts)
    assert "B1" in error and "B2" in error
