"""#110 D3: a HELD expiry close keeps its close behaviour after the hold.

Before: the HELD row had no `intent`, and its category and tier lived only in
`hold_json`, which the release clears. Restart recovery then chased at MED
with no rejection-hold deadline; the resume after a repeated-rejection hold
lost `intent=close` and the expiry-only fields deadline-close pricing needs.
"""
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry, expiry_close_resume as ecr, order_hold_gate, order_release
from backend.api.algo.chase_close_pricing import is_deadline_close
from backend.api.background_tasks import order_tasks


def _row(detail, intent="close"):
    return SimpleNamespace(id=5, detail=detail, intent=intent)


def _loader(row):
    return AsyncMock(return_value=row)


def test_staging_detail_records_the_tier_for_an_expiry_close_only():
    assert ecr.staging_detail(ecr.EXPIRY_HOLD_REASON, "CHASE_HIGH") == \
        "Pending: expiry close (held by default) · chase tier HIGH"
    assert ecr.staging_detail(ecr.EXPIRY_HOLD_REASON, "CHASE_MED").endswith("chase tier MED")
    assert ecr.staging_detail("agent close", "CHASE_HIGH") == "Pending: agent close"
    assert ecr.staging_detail(ecr.EXPIRY_HOLD_REASON, "LIMIT") == \
        "Pending: expiry close (held by default)"


def test_tier_and_category_are_read_back_after_the_release_rewrote_detail():
    released = ecr.staging_detail(ecr.EXPIRY_HOLD_REASON, "CHASE_HIGH") + \
        " · released by auto-release at 2026-12-29T18:10:00+00:00"
    assert ecr.is_expiry_close_row(_row(released)) and ecr.row_tier(_row(released)) == "high"
    assert not ecr.is_expiry_close_row(_row("Pending: agent close · released by x"))
    assert ecr.row_tier(_row("Pending: expiry close (held by default)")) is None


def test_staging_persists_intent_and_tier_on_the_row():
    """`record_held_order` writes both; the expiry engine asks for a close."""
    src = inspect.getsource(order_hold_gate.record_held_order)
    assert "intent=intent" in src and "staging_detail(reason, price_policy)" in src
    assert inspect.signature(order_hold_gate.record_held_order).parameters["intent"].default is None
    staged = inspect.getsource(expiry.ExpiryEngine.close_positions)
    assert 'price_policy=price_policy, intent="close"' in staged
    assert f'reason="{ecr.EXPIRY_HOLD_REASON}"' in staged


@pytest.mark.asyncio
async def test_restart_recovery_resumes_at_the_rows_tier_with_rejection_hold():
    high = _row(ecr.staging_detail(ecr.EXPIRY_HOLD_REASON, "CHASE_HIGH") + " · released by a")
    assert await ecr.resume_kwargs(5, load_row=_loader(high)) == \
        {"level": "high", "rejection_hold_eligible": True}
    med = _row(ecr.staging_detail(ecr.EXPIRY_HOLD_REASON, "CHASE_MED") + " · released by a")
    assert (await ecr.resume_kwargs(5, load_row=_loader(med)))["level"] == "med"
    legacy = _row("Pending: expiry close (held by default) · released by a")  # staged pre-fix
    assert await ecr.resume_kwargs(5, load_row=_loader(legacy)) == \
        {"level": "high", "rejection_hold_eligible": True}


@pytest.mark.asyncio
async def test_restart_recovery_of_any_other_row_is_unchanged():
    other = _row("Pending: agent close · released by a")
    assert await ecr.resume_kwargs(5, load_row=_loader(other)) == {"level": "med"}
    assert await ecr.resume_kwargs(5, load_row=_loader(None)) == {"level": "med"}
    assert await ecr.resume_kwargs(5, load_row=AsyncMock(side_effect=RuntimeError("db"))) == \
        {"level": "med"}


@pytest.mark.asyncio
async def test_stuck_open_retry_passes_the_rows_own_tier_to_the_chase():
    high = _row(ecr.staging_detail(ecr.EXPIRY_HOLD_REASON, "CHASE_HIGH") + " · released by a")
    chase = AsyncMock(return_value=None)
    with patch.object(order_release, "_verify_stuck_open_resume", AsyncMock(return_value="ok")), \
            patch.object(order_release, "_chase_released", chase), \
            patch.object(ecr, "_load_row", AsyncMock(return_value=high)):
        await order_tasks._stuck_open_retry_chase(5, "ZG0790", "GOLDM26DEC130000CE", "MCX",
                                                  "SELL", 2, "NRML", 7)
    assert chase.await_args.args == (5, "ZG0790", "GOLDM26DEC130000CE", "MCX", "SELL", 2, "NRML")
    assert chase.await_args.kwargs == {"agent_id": 7, "level": "high",
                                       "rejection_hold_eligible": True}


@pytest.mark.asyncio
async def test_resume_after_a_second_hold_restores_deadline_close_config():
    from backend.api.routes.orders_helpers import _live_chase_config
    row = _row(ecr.staging_detail(ecr.EXPIRY_HOLD_REASON, "CHASE_HIGH") + " · released by a")
    cfg = _live_chase_config("high", intent=None, product="NRML")
    assert not is_deadline_close(cfg)  # characterise: what the resume used to chase with
    await ecr.restore_after_hold(cfg, 5, "MCX", load_row=_loader(row))
    assert cfg.intent == "close" and cfg.rejection_hold_policy is not None
    assert cfg.rejection_hold_close_time_utc is not None and is_deadline_close(cfg)


@pytest.mark.asyncio
async def test_resume_after_a_hold_leaves_other_rows_alone():
    from backend.api.routes.orders_helpers import _live_chase_config
    cfg = _live_chase_config("med", intent=None, product="NRML")
    await ecr.restore_after_hold(cfg, 5, "MCX", load_row=_loader(_row("Pending: agent order")))
    await ecr.restore_after_hold(cfg, 5, "MCX", load_row=AsyncMock(side_effect=RuntimeError("db")))
    assert cfg.intent is None and getattr(cfg, "rejection_hold_policy", None) is None


@pytest.mark.asyncio
async def test_resume_chase_after_hold_calls_the_restore():
    seen = {}

    async def _fake_chase(**kw):
        seen.update(kw)
    row = _row(ecr.staging_detail(ecr.EXPIRY_HOLD_REASON, "CHASE_HIGH"))
    with patch.object(ecr, "_load_row", AsyncMock(return_value=row)), \
            patch("backend.api.algo.chase.chase_order", _fake_chase):
        await order_release._resume_chase_after_hold(
            5, "ZG0790", "GOLDM26DEC130000CE", "MCX", "SELL", 2, "NRML", None, 0, "high", 7)
    assert seen["cfg"].intent == "close" and is_deadline_close(seen["cfg"])
    assert seen["algo_order_id"] == 5 and seen["quantity"] == 2
