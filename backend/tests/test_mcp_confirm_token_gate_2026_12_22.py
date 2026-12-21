"""MCP confirm-token gate — mint validation, single-use redemption, purpose
binding, expiry and missing-token refusal.

Backs the browser spec `frontend/e2e/research_place_order_verify.spec.js`,
whose four real-backend round trips (mint 400s, missing-token 403,
mismatched-purpose 403, mint → place → replay) are documented skips there.
Those browser assertions reach the live `/api/mcp/confirm-token` and
`/api/mcp/place-order` routes, which a dead API proxy cannot serve, so the
token-store contract they assert is pinned here instead.

No broker is touched: the token store is the module-level dict in
`backend.api.routes.lab`, the audit write is patched, and the handlers are
invoked through `.fn` with a stub request. The forward of a valid
place-order into the ticket pipeline is covered by
`test_rbac_wave1_w4_trader_account_scope.py` and
`test_prod_ticket_gates_halt_shadow.py::TestMcpPlaceOrderSharesTheTicketGate`.
"""

from __future__ import annotations

import re
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes import lab
from backend.api.routes.lab import McpController
from backend.api.routes.lab_schemas import MintTokenRequest, PlaceOrderRequest


@pytest.fixture(autouse=True)
def _clean_token_store():
    lab._confirm_tokens.clear()
    yield
    lab._confirm_tokens.clear()


@pytest.fixture
def ctrl():
    return McpController(owner=None)


@pytest.fixture
def request_stub():
    return SimpleNamespace(state=SimpleNamespace(token_payload={"role": "designated", "sub": "op"}))


@pytest.fixture
def audit():
    with patch.object(lab, "_user_id", return_value=1), \
         patch.object(lab, "_res_mcp_audit", new=AsyncMock()) as m:
        yield m


def _place_mint(**over):
    base = dict(
        account="ZG0790", kind="place", tradingsymbol="NIFTY25APRFUT",
        side="SELL", quantity=50, mode="paper", order_type="LIMIT", price=22150.5,
    )
    base.update(over)
    return MintTokenRequest(**base)


def _place_req(token: str, **over):
    base = dict(
        confirm_token=token, account="ZG0790", tradingsymbol="NIFTY25APRFUT",
        side="SELL", quantity=50, mode="paper", order_type="LIMIT", price=22150.5,
    )
    base.update(over)
    return PlaceOrderRequest(**base)


@pytest.mark.asyncio
async def test_mint_valid_place_returns_32_hex_token_with_ttl_and_purpose(ctrl, request_stub, audit):
    res = await McpController.mint_confirm_token.fn(ctrl, data=_place_mint(), request=request_stub)
    assert re.fullmatch(r"[0-9a-f]{32}", res.token)
    assert 50 < res.expires_in <= 60
    assert "SELL 50 NIFTY25APRFUT" in res.purpose


@pytest.mark.asyncio
async def test_mint_rejects_empty_account_for_order_kinds(ctrl, request_stub, audit):
    with pytest.raises(HTTPException) as exc:
        await McpController.mint_confirm_token.fn(
            ctrl, data=_place_mint(account=""), request=request_stub)
    assert exc.value.status_code == 400
    assert "account is required" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_mint_rejects_invalid_side(ctrl, request_stub, audit):
    with pytest.raises(HTTPException) as exc:
        await McpController.mint_confirm_token.fn(
            ctrl, data=_place_mint(side="FOO"), request=request_stub)
    assert exc.value.status_code == 400
    assert "BUY or SELL" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_place_order_with_empty_token_is_refused_403(ctrl, request_stub, audit):
    with pytest.raises(HTTPException) as exc:
        await McpController.place_order.fn(ctrl, data=_place_req(""), request=request_stub)
    assert exc.value.status_code == 403
    assert "token" in str(exc.value.detail).lower()


@pytest.mark.asyncio
async def test_place_order_with_swapped_side_is_refused_and_token_survives(ctrl, request_stub, audit):
    minted = await McpController.mint_confirm_token.fn(ctrl, data=_place_mint(), request=request_stub)
    with pytest.raises(HTTPException) as exc:
        await McpController.place_order.fn(
            ctrl, data=_place_req(minted.token, side="BUY"), request=request_stub)
    assert exc.value.status_code == 403
    assert re.search(r"match|purpose", str(exc.value.detail), re.IGNORECASE)
    # A purpose mismatch does not burn the token: the entry is still live
    # for the exact order it was minted for.
    assert lab._consume_token(minted.token, 1, lab._confirm_tokens[minted.token]["purpose_hash"]) is None


@pytest.mark.asyncio
async def test_token_is_single_use_replay_refused(ctrl, request_stub, audit):
    minted = await McpController.mint_confirm_token.fn(ctrl, data=_place_mint(), request=request_stub)
    ph = lab._confirm_tokens[minted.token]["purpose_hash"]
    assert lab._consume_token(minted.token, 1, ph) is None
    replay = lab._consume_token(minted.token, 1, ph)
    assert replay is not None
    assert re.search(r"used|unknown|already", replay, re.IGNORECASE)


def test_expired_token_is_refused_and_dropped():
    # _consume_token prunes expired entries before its own lookup, so an
    # expired token is reported as unknown; the "Token expired" branch is
    # unreachable. The refusal itself (the security property) holds.
    tok, _exp = lab._mint_token(1, "ph-expired")
    lab._confirm_tokens[tok]["expires_at"] = int(time.time()) - 1
    err = lab._consume_token(tok, 1, "ph-expired")
    assert err is not None
    assert re.search(r"expired|unknown|already", err, re.IGNORECASE)
    assert tok not in lab._confirm_tokens


def test_token_bound_to_issuing_user():
    tok, _exp = lab._mint_token(1, "ph-user")
    assert lab._consume_token(tok, 2, "ph-user") == "Token issued to a different user"


def test_unknown_token_is_refused():
    assert lab._consume_token("0" * 32, 1, "ph") == "Unknown or already-used token"
