"""Shared fixtures for tests whose subject is not #224 ownership or the #227
replace path (both are covered in test_takeover_and_replace_224_227)."""
from unittest.mock import AsyncMock, patch

import pytest


class _AllOrders(set):
    def __contains__(self, item):
        return True


@pytest.fixture(autouse=True)
def agent_owns_every_order():
    with patch("backend.api.algo.order_replace.require_owner", AsyncMock()), \
         patch("backend.api.algo.actions_live.own_order_ids",
               AsyncMock(return_value=_AllOrders())):
        yield


@pytest.fixture(autouse=True)
def replace():
    """The route and agent modify, stubbed at the replace seam."""
    with patch("backend.api.algo.order_replace.replace_order",
               AsyncMock(side_effect=lambda broker, account, order_id, *a, **k: order_id)) as m:
        yield m
