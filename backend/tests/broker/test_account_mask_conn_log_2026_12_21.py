"""Raw broker account ids must not reach conn-service / client log lines.

Root cause: `service/routes.py` (and app/client modules) use a plain
`logging.getLogger`, which bypasses `get_logger()`'s `_AccountMaskFilter`, so
`conn_service: broker dispatch failed: DH3747.orders` hit the journal raw.
"""
from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.testing import TestClient

RAW = "DH3747"


@pytest.fixture
def conn_app():
    with patch('backend.brokers.service.app._init_connections_on_startup', new_callable=AsyncMock), \
         patch('backend.brokers.service.app._start_kite_ticker', new_callable=AsyncMock):
        from backend.brokers.service.app import create_app
        yield create_app()


def _texts(caplog):
    out = []
    for r in caplog.records:
        out.append(r.getMessage())
        if r.exc_text:
            out.append(r.exc_text)
    return "\n".join(out)


def test_dispatch_failed_log_masks_account(conn_app, caplog):
    from backend.shared.helpers.utils import mask_account
    with TestClient(app=conn_app) as client:
        with patch('backend.brokers.registry.get_broker') as gb:
            broker = MagicMock()
            broker.orders.side_effect = RuntimeError(f"boom for {RAW}")
            gb.return_value = broker
            with caplog.at_level(logging.ERROR, logger="backend.brokers.service.routes"):
                resp = client.post(f"/internal/broker/{RAW}/call/orders",
                                   json={"args": [], "kwargs": {}})
    assert resp.status_code in (200, 201)
    assert resp.json()["ok"] is False
    text = _texts(caplog)
    assert "broker dispatch failed" in text
    assert RAW not in text
    assert f"{mask_account(RAW)}.orders" in text


@pytest.mark.parametrize("mod", [
    "backend.brokers.service.routes", "backend.brokers.service.app",
    "backend.brokers.client.sync", "backend.brokers.client.api",
    "backend.brokers.client.remote_broker",
])
def test_plain_loggers_carry_mask_filter(mod, caplog):
    import importlib
    m = importlib.import_module(mod)
    import backend.shared.helpers.ramboq_logger  # noqa: F401  (attaches the filters)
    with caplog.at_level(logging.WARNING, logger=m.logger.name):
        m.logger.warning("verify_postback (%s) failed: KeyError %r", RAW, RAW)
    text = _texts(caplog)
    assert RAW not in text
    assert "failed" in text


def test_mask_accounts_on_idempotent():
    from backend.shared.helpers.ramboq_logger import mask_accounts_on
    lg = logging.getLogger("test.mask.idem")
    mask_accounts_on(lg)
    mask_accounts_on(lg)
    assert len(lg.filters) == 1
