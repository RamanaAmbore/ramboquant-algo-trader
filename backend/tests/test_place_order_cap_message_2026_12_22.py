"""place_order capability refusal carries the operator-visible message.

The /pulse e2e (order_placement_from_pulse 2b) used to POST /api/orders/ticket as
an admin session and assert the 403 body "Capability 'place_order' required".
Behind the dead API proxy that round trip cannot run, so the same contract is
pinned here at the guard that produces it (backend/api/rbac.py require_capability
/ cap_guard). Route wiring (guards=[cap_guard("place_order")]) is covered by
test_order_placement_and_nav_rbac_2026_10_31.py.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import PermissionDeniedException

from backend.api.rbac import cap_guard


def _conn(role: str):
    conn = MagicMock()
    conn.state.token_payload = {"role": role, "sub": f"{role}-user", "tv": 1}
    return conn


@pytest.mark.asyncio
async def test_admin_refusal_names_place_order_capability():
    guard = cap_guard("place_order")
    with patch("backend.api.auth_guard.jwt_guard", new=AsyncMock()):
        with pytest.raises(PermissionDeniedException, match="Capability 'place_order' required"):
            await guard(_conn("admin"), None)
