"""4xx `detail` must not echo DB / broker-lookup internals (SQL text, bound
params, registry contents) for non-user-facing causes; the real exception is
logged server-side instead."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

LEAK = "(psycopg.errors.UniqueViolation) INSERT INTO hedge_proxies VALUES ('s3cret-param')"


def _session_failing_commit():
    s = MagicMock()
    s.commit = AsyncMock(side_effect=RuntimeError(LEAK))
    s.rollback = AsyncMock()
    s.add = MagicMock()
    return s


@pytest.mark.asyncio
async def test_strategy_update_conflict_does_not_leak_sql():
    from backend.api.routes import strategies as st
    s = _session_failing_commit()
    row = SimpleNamespace(updated_at=None)
    data = st.StrategyUpdate()
    with pytest.raises(HTTPException) as ei:
        await st._strat_apply_update_fields(s, row, data)
    assert ei.value.status_code == 409
    assert "s3cret" not in ei.value.detail and "INSERT" not in ei.value.detail
    s.rollback.assert_awaited_once()


def _patched_session(sess):
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=sess)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm)


@pytest.mark.asyncio
async def test_hedge_proxy_create_conflict_does_not_leak_sql():
    from backend.api.routes import hedge_proxies as hp
    sess = _session_failing_commit()
    with patch.object(hp, "async_session", _patched_session(sess)):
        ctl = hp.HedgeProxiesController(owner=None)
        with pytest.raises(HTTPException) as ei:
            await ctl.create_proxy.fn(
                ctl, hp.HedgeProxyCreate(proxy_symbol="a", target_root="b"))
    assert ei.value.status_code == 409
    assert "s3cret" not in ei.value.detail and "INSERT" not in ei.value.detail


@pytest.mark.asyncio
async def test_hedge_proxy_update_conflict_does_not_leak_sql():
    from backend.api.routes import hedge_proxies as hp
    sess = _session_failing_commit()
    sess.get = AsyncMock(return_value=SimpleNamespace(
        proxy_symbol="a", target_root="b", is_active=True, note="", correlation=1.0))
    with patch.object(hp, "async_session", _patched_session(sess)):
        ctl = hp.HedgeProxiesController(owner=None)
        with pytest.raises(HTTPException) as ei:
            await ctl.update_proxy.fn(ctl, 1, hp.HedgeProxyUpdate(note="x"))
    assert ei.value.status_code == 409
    assert "s3cret" not in ei.value.detail and "INSERT" not in ei.value.detail


@pytest.mark.asyncio
async def test_reconcile_unknown_account_does_not_leak_lookup_error():
    from backend.api.routes import orders as od
    ctl = od.OrdersController(owner=None)
    req = MagicMock()
    with patch.object(od, "is_admin_request", return_value=True), \
            patch("backend.brokers.get_broker",
                  side_effect=KeyError("registry dump: ZG0001, ZG0002")):
        with pytest.raises(HTTPException) as ei:
            await ctl.reconcile_single_order.fn(
                ctl, "OID1", req, od.ReconcileSingleRequest(account="ZGX"))
    assert ei.value.status_code == 404
    assert ei.value.detail == "account ZGX not loaded"
