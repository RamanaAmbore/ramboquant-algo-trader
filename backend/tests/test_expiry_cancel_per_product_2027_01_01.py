"""#110 G14: an operator cancel of one product's held close does not suppress the other product's leg."""
import inspect
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.algo import actions_live
from backend.api.algo.expiry_operator_cancel import OPERATOR_CANCEL_MARK
from backend.api.models import AlgoOrder

SYM = "GOLDM26DEC130000CE"


async def _suppressed(tmp_path, **kw):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/o.db")
    async with engine.begin() as c:
        await c.run_sync(AlgoOrder.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        s.add(AlgoOrder(account="AA0001", symbol=SYM, exchange="MCX", transaction_type="SELL", quantity=1,
                        product="NRML", status="CANCELLED", broker_order_id="", agent_id=7, engine="live", mode="live",
                        detail=f"x · {OPERATOR_CANCEL_MARK}", created_at=datetime.now(timezone.utc)))
        await s.commit()
    with patch("backend.api.database.async_session", maker):
        got = await actions_live._al_agent_close_recently_cancelled_this_session(
            7, "AA0001", SYM, "MCX", "SELL", operator_only=True, **kw)
    await engine.dispose()
    return got


@pytest.mark.asyncio
@pytest.mark.parametrize("kw, expected", [({"product": "NRML"}, True), ({"product": "MIS"}, False), ({}, True)])
async def test_suppression_is_per_product_when_the_leg_names_one(tmp_path, kw, expected):
    assert await _suppressed(tmp_path, **kw) is expected


def test_the_expiry_close_passes_the_legs_product():
    from backend.api.algo.expiry import ExpiryEngine
    assert "operator_only=True, product=pos.product" in inspect.getsource(ExpiryEngine.close_positions)
