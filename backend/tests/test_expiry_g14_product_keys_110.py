"""#110 G14: one symbol held under two products is two legs; the cycle's
staged / restage / dead-man / stale-row / close-plan reads key by product too."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_close_plan as cp
from backend.api.algo.expiry_cycle_rules import restage_keys
from backend.api.algo.expiry_cycle_stage import stage_exchange
from backend.api.algo.expiry_cycles import _leg_key, cycle_window_utc, has_leg, legs_staged_in_cycle
from backend.api.algo.expiry_deadman import unhandled_legs
from backend.api.algo.expiry_stale_hold import stale_rows

CLOSE = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
A, SYM = "TEST001", "GOLD26DEC100000CE"


def _at(cycle):
    return cycle_window_utc(cycle, CLOSE)[0] + timedelta(minutes=1)


def _row(i=1, product="NRML", status="UNFILLED", cycle=2):
    return SimpleNamespace(id=i, account=A, symbol=SYM, transaction_type="BUY", product=product,
                           status=status, detail="", broker_order_id="", created_at=_at(cycle),
                           filled_at=None, last_attempt_at=None)


def _pos(product):
    return SimpleNamespace(account=A, tradingsymbol=SYM, residual_qty=-100, product=product)


def test_a_row_of_one_product_does_not_mark_the_other_product_staged():
    done = legs_staged_in_cycle([_row(product="NRML")], 2, CLOSE)
    assert has_leg(done, _leg_key(_pos("NRML")))
    assert not has_leg(done, _leg_key(_pos("MIS")))


def test_a_row_without_a_product_counts_for_every_product():
    done = legs_staged_in_cycle([_row(product="")], 2, CLOSE)
    assert has_leg(done, _leg_key(_pos("NRML"))) and has_leg(done, _leg_key(_pos("MIS")))


def test_restage_is_decided_per_product():
    rows = [_row(1, "NRML", "UNFILLED"), _row(2, "MIS", "OPEN")]
    retry = restage_keys(rows, 2, CLOSE)
    assert has_leg(retry, _leg_key(_pos("NRML")))
    assert not has_leg(retry, _leg_key(_pos("MIS")))


def test_dead_man_reports_the_product_with_no_row():
    legs = [_pos("NRML"), _pos("MIS")]
    assert unhandled_legs(legs, [_row(product="NRML", status="HELD")], 2, CLOSE) == [legs[1]]


def test_stale_rows_leave_the_other_product_alone():
    rows = [_row(1, "NRML", "HELD", cycle=1), _row(2, "MIS", "HELD", cycle=1)]
    assert [r.id for r in stale_rows(rows, [_pos("MIS")], 2, CLOSE)] == [2]


def test_close_plan_order_status_per_product():
    got = cp.order_statuses([_row(1, "NRML", "FILLED"), _row(2, "MIS", "HELD")])
    assert cp.status_of(got, A, SYM, "NRML") == ("FILLED", 1)
    assert cp.status_of(got, A, SYM, "MIS") == ("HELD", 2)
    assert cp.status_of(got, A, SYM, "CNC") == (None, None)


@pytest.mark.asyncio
async def test_stage_exchange_stages_the_other_product_once_and_not_the_staged_one():
    now = cycle_window_utc(2, CLOSE)[0] + timedelta(minutes=2)
    legs = [_pos("NRML"), _pos("MIS")]
    engine = SimpleNamespace(close_positions=AsyncMock(), _instruments_cache={})
    rows = AsyncMock(return_value=[_row(product="NRML", status="OPEN")])
    with patch("backend.api.algo.expiry_stale_hold.supersede_earlier_cycle_holds", AsyncMock()):
        await stage_exchange(SimpleNamespace(id=1, slug="x"), engine, "MCX", legs,
                             (CLOSE - now).total_seconds() / 60.0, 2, now, now, rows,
                             lambda *a: CLOSE)
    assert [p.product for call in engine.close_positions.await_args_list
            for p in call.args[0]] == ["MIS"]


def test_a_position_without_a_product_is_covered_by_any_product_row():
    done = legs_staged_in_cycle([_row(product="NRML")], 2, CLOSE)
    assert has_leg(done, _leg_key(_pos("")))
    assert cp.status_of(cp.order_statuses([_row(4, "MIS", "HELD")]), A, SYM, "") == ("HELD", 4)

