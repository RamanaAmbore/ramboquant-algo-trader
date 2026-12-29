"""#56 G1: a live row with no broker id is never REJECTED (final) while its
place call can still be in flight, for a HALT-deferred take-profit row, or
when the broker book already holds the order under the row's tag."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.routes import orders_no_id_guard as g
from backend.api.routes.orders import _rco_reconcile_no_id_row, _single_row_locked_update


def _row(**kw):
    kw.setdefault("id", 7)
    kw.setdefault("status", "OPEN")
    kw.setdefault("detail", "")
    kw.setdefault("broker_order_id", "")
    kw.setdefault("symbol", "X")
    kw.setdefault("transaction_type", "BUY")
    kw.setdefault("created_at", datetime.now(timezone.utc) - timedelta(minutes=30))
    return SimpleNamespace(**kw)


def _session(row):
    res = MagicMock()
    res.scalars.return_value.all.return_value = [row]
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=res)
    s.commit = AsyncMock()
    return s


def test_young_row_is_skipped():
    assert g.no_id_row_must_wait(_row(created_at=datetime.now(timezone.utc))) is True


def test_naive_created_at_is_treated_as_utc():
    r = _row(created_at=datetime.now(timezone.utc).replace(tzinfo=None))
    assert g.no_id_row_must_wait(r) is True


def test_halt_deferred_tp_row_is_skipped():
    assert g.no_id_row_must_wait(_row(detail="x · [HALT] TP arm deferred")) is True
    assert g.no_id_row_must_wait(_row(detail="[HALT] TP retry claimed")) is True


def test_old_plain_row_may_be_judged():
    assert g.no_id_row_must_wait(_row()) is False


@pytest.mark.asyncio
async def test_young_row_never_opens_a_session():
    r = _row(created_at=datetime.now(timezone.utc))
    with patch("backend.api.routes.orders_postback._pb_should_withhold_status",
               return_value=False), \
         patch("backend.api.database.async_session") as sess:
        assert await _rco_reconcile_no_id_row(r) is False
    sess.assert_not_called()


@pytest.mark.asyncio
async def test_order_found_by_tag_is_adopted_not_rejected():
    r = _row()
    s = _session(r)
    with patch("backend.api.routes.orders_postback._pb_should_withhold_status",
               return_value=False), \
         patch.object(g, "find_order_id_by_tag",
                      AsyncMock(return_value=(True, "K99"))), \
         patch("backend.api.database.async_session", return_value=s):
        dropped = await _rco_reconcile_no_id_row(r)
    assert dropped is False
    assert r.status == "OPEN"
    assert r.broker_order_id == "K99"


@pytest.mark.asyncio
async def test_book_unavailable_never_rejects():
    r = _row()
    with patch("backend.api.routes.orders_postback._pb_should_withhold_status",
               return_value=False), \
         patch.object(g, "find_order_id_by_tag",
                      AsyncMock(return_value=(False, None))), \
         patch("backend.api.database.async_session") as sess:
        assert await _rco_reconcile_no_id_row(r) is False
    assert r.status == "OPEN"
    sess.assert_not_called()


@pytest.mark.asyncio
async def test_confirmed_absent_old_row_is_rejected():
    r = _row()
    s = _session(r)
    with patch("backend.api.routes.orders_postback._pb_should_withhold_status",
               return_value=False), \
         patch.object(g, "find_order_id_by_tag",
                      AsyncMock(return_value=(True, None))), \
         patch("backend.api.database.async_session", return_value=s):
        assert await _rco_reconcile_no_id_row(r) is True
    assert r.status == "REJECTED"


@pytest.mark.asyncio
async def test_id_seeded_between_read_and_lock_blocks_the_write():
    r = _row(broker_order_id="K5")  # the locked re-read sees the seeded id
    s = _session(r)
    mut = MagicMock()
    with patch("backend.api.database.async_session", return_value=s):
        ok = await _single_row_locked_update(
            7, {"OPEN"}, mut, guard=lambda row: not (row.broker_order_id or "").strip())
    assert ok is False
    mut.assert_not_called()
    s.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_find_order_id_by_tag_matches_tag_symbol_side():
    rows = [
        SimpleNamespace(order_id="A1", tag="rq-7", tradingsymbol="X",
                        transaction_type="BUY", status="OPEN"),
        SimpleNamespace(order_id="A2", tag="rq-70", tradingsymbol="X",
                        transaction_type="BUY", status="OPEN"),
    ]
    resp = SimpleNamespace(rows=rows)
    with patch.object(g, "_fetch_book", AsyncMock(return_value=resp)), \
         patch.object(g, "_book_proves_absence", return_value=True):
        assert await g.find_order_id_by_tag(_row()) == (True, "A1")
        assert await g.find_order_id_by_tag(_row(id=8)) == (True, None)


@pytest.mark.asyncio
async def test_find_order_id_by_tag_failure_is_unavailable():
    with patch.object(g, "_fetch_book", AsyncMock(side_effect=RuntimeError("x"))):
        assert await g.find_order_id_by_tag(_row()) == (False, None)
