"""Paper ticket take-profit persistence and recent-orders serialization.

The Order Activity chips `tp:+30.0%` (`.log-chip-tp`) come from the
`target_pct` the paper ticket persisted, read back through the same
`AlgoOrderInfo` serializer (`_chase_row_to_info`) that `GET /api/orders/algo/recent`
uses. This pins that round-trip for a paper ticket that sets a target.

Covers `_opp_paper_persist_row` (backend/api/routes/orders_place_persist.py)
-> `AlgoOrder.target_pct` -> `_chase_row_to_info` (backend/api/routes/orders_rows.py).
The `basket_tag` half is intentionally not asserted here: the single-ticket
request schema (`TicketOrderRequest`) has no `basket_tag` field, and the paper
persist path never writes the column (only backend/api/routes/orders_basket.py
does). See the report accompanying this test for the open gap.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _fake_paper_ticket(**over):
    base = dict(
        mode="paper", side="BUY", tradingsymbol="NIFTY25JUL24000CE",
        quantity=1, exchange="NFO", account="ZG0790",
        order_type="LIMIT", price=100.0, chase=False,
        chase_aggressiveness="low", product="NRML", variety="regular",
        target_pct=None, template_id=None, strategy_id=None,
        intent=None, source="ticket", mcp_request_id=None,
    )
    base.update(over)
    return MagicMock(**base)


def _session_mock(assigned_id: int):
    """Stamps `.id` on every row passed to `.add()` and records the rows."""
    inst = AsyncMock()
    inst.__aenter__.return_value = inst
    inst.__aexit__.return_value = False
    added_rows: list = []

    def _add(obj):
        obj.id = assigned_id
        added_rows.append(obj)

    inst.add = MagicMock(side_effect=_add)
    inst.commit = AsyncMock()
    return MagicMock(return_value=inst), added_rows


@pytest.mark.asyncio
async def test_paper_ticket_target_pct_persists_and_serializes_for_activity_chip():
    from backend.api.routes.orders_place_persist import _opp_paper_persist_row
    from backend.api.routes.orders_rows import _chase_row_to_info

    data = _fake_paper_ticket(target_pct=0.30)
    request = MagicMock()
    request.scope = {"state": {"request_id": None}}
    session_factory, added_rows = _session_mock(assigned_id=9101)

    with patch("backend.api.database.async_session", session_factory), \
         patch("backend.api.algo.agent_engine.get_agent_id_by_slug",
               new=AsyncMock(return_value=1)):
        row_id = await _opp_paper_persist_row(
            data, request, "ZG0790", "NIFTY25JUL24000CE", "BUY", 1,
        )

    assert row_id == 9101
    assert len(added_rows) == 1
    # Persisted: the requested take-profit fraction is stored on the row.
    assert float(added_rows[0].target_pct) == pytest.approx(0.30)

    # Serialized: the recent-orders serializer returns the same fraction, which
    # the frontend renders as `tp:+30.0%`.
    info = _chase_row_to_info(
        added_rows[0], masked_acct=lambda a: a, child_map={},
    )
    assert info.id == 9101
    assert info.target_pct == pytest.approx(0.30)
    assert info.mode == "paper"
    assert info.source == "ticket"


@pytest.mark.asyncio
async def test_paper_ticket_without_target_persists_no_tp_chip_value():
    from backend.api.routes.orders_place_persist import _opp_paper_persist_row
    from backend.api.routes.orders_rows import _chase_row_to_info

    data = _fake_paper_ticket(target_pct=None)
    request = MagicMock()
    request.scope = {"state": {"request_id": None}}
    session_factory, added_rows = _session_mock(assigned_id=9102)

    with patch("backend.api.database.async_session", session_factory), \
         patch("backend.api.algo.agent_engine.get_agent_id_by_slug",
               new=AsyncMock(return_value=1)):
        await _opp_paper_persist_row(
            data, request, "ZG0790", "NIFTY25JUL24000CE", "BUY", 1,
        )

    assert added_rows[0].target_pct is None
    info = _chase_row_to_info(added_rows[0], masked_acct=lambda a: a, child_map={})
    assert info.target_pct is None
