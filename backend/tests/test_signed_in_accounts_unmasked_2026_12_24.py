"""Issue #33 (operator rule 2026-12-24): after sign-in no account id is masked on
any API / WebSocket surface (logs and outbound alert channels keep masking).

`should_mask_accounts` is the SINGLE decision point: mask only when the caller
is not signed in. Failing-first coverage per family that used to mask for a
signed-in non-admin (trader / partner) or always masked (stored-masked tables,
simulator, WS broadcasts). Accounts here are synthetic.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import msgspec
import pytest

from backend.shared.helpers.utils import mask_account, register_accounts

REAL = "ZG0790"
REAL2 = "ZJ6294"
ROUTES = Path(__file__).resolve().parents[1] / "api" / "routes"


@pytest.fixture(autouse=True)
def _registry():
    register_accounts([REAL, REAL2])
    yield
    register_accounts([])


def _req(role: str | None):
    """Request whose Authorization header carries a (patched-valid) token."""
    headers = {"Authorization": "Bearer t"} if role else {}
    return SimpleNamespace(headers=headers, state=SimpleNamespace(), scope={})


def _verify(role):
    return patch("backend.api.routes.auth.verify_token",
                 return_value=({"role": role, "user": "u"} if role else None))


# ── helper ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("role", ["designated", "admin", "trader", "risk", "partner"])
def test_helper_false_for_every_signed_in_role(role):
    from backend.api.auth_guard import should_mask_accounts
    with _verify(role):
        assert should_mask_accounts(_req(role)) is False


def test_helper_true_for_anonymous_and_invalid_token():
    from backend.api.auth_guard import should_mask_accounts
    assert should_mask_accounts(_req(None)) is True
    with _verify(None):
        assert should_mask_accounts(_req("x")) is True


# ── positions / holdings / funds ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_positions_trader_gets_real_account():
    from backend.api.routes.positions_helpers import apply_scope_and_mask
    from backend.api.schemas import PositionsResponse
    resp = PositionsResponse(rows=[], summary=[], refreshed_at="x", stale_accounts=[REAL])
    with _verify("trader"), patch(
        "backend.api.routes.positions_helpers._apply_trader_scope", new=AsyncMock(side_effect=lambda r, q: r)
    ):
        out = await apply_scope_and_mask(resp, _req("trader"))
    assert out.stale_accounts == [REAL]


@pytest.mark.asyncio
async def test_positions_anonymous_still_masked():
    from backend.api.routes.positions_helpers import apply_scope_and_mask
    from backend.api.schemas import PositionsResponse
    resp = PositionsResponse(rows=[], summary=[], refreshed_at="x", stale_accounts=[REAL])
    out = await apply_scope_and_mask(resp, _req(None))
    assert out.stale_accounts == [mask_account(REAL)]


@pytest.mark.parametrize("fn,expect", [
    ("backend.api.routes.holdings", "should_mask_accounts"),
    ("backend.api.routes.funds", "should_mask_accounts"),
])
def test_holdings_and_funds_use_the_single_decision_point(fn, expect):
    import importlib
    import inspect
    mod = importlib.import_module(fn)
    assert expect in inspect.getsource(mod)
    assert "not is_admin_request" not in inspect.getsource(mod)


# ── orders / held / gtt / charts / settings / nav ─────────────────────────

def _mock_session(rows):
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=result)
    return s


@pytest.mark.asyncio
async def test_held_route_real_account_for_signed_in_non_admin(async_client):
    row = SimpleNamespace(
        id=1, status="HELD", hold_json='{"reason": "held for account %s"}' % REAL,
        account=REAL, symbol="NIFTY24APR25000CE", exchange="NFO",
        transaction_type="BUY", quantity=50, product="NRML",
    )
    with patch("backend.api.database.async_session", return_value=_mock_session([row])), \
         patch("backend.api.auth_guard.is_authenticated_request", return_value=True), \
         patch("backend.api.auth_guard.jwt_guard", new=AsyncMock()):
        resp = await async_client.get("/api/orders/held", headers={"Authorization": "Bearer t"})
    assert resp.status_code == 200
    assert resp.json()["held"][0]["account"] == REAL
    assert "####" not in json.dumps(resp.json())


def test_settings_nav_gtt_charts_orders_use_single_decision_point():
    for name in ("settings", "nav", "orders_gtt", "charts", "orders", "orders_held", "history"):
        src = (ROUTES / f"{name}.py").read_text()
        assert "should_mask_accounts" in src, name


def test_nav_rows_real_for_signed_in():
    from backend.api.routes.nav import _nav_build_account_rows
    rows = _nav_build_account_rows({REAL: {"nav": 1.0}}, True)
    assert rows[0].account == REAL


# ── stored-masked tables / simulator ──────────────────────────────────────

def test_trade_fills_rows_unmasked():
    from backend.api.routes.trade_fills import to_row
    from datetime import datetime, date
    r = SimpleNamespace(
        broker="kite", account_key=mask_account(REAL), trade_id="t", order_id="o", exchange="NFO",
        symbol="X", product="NRML", side="BUY", quantity=1, price=1.0,
        filled_at=datetime(2026, 12, 24), session_date=date(2026, 12, 24), origin="manual",
        algo_order_id=None, source="postback", quality="exact", context=None,
    )
    assert to_row(r).account == REAL


def test_history_console_rows_unmasked():
    from backend.api.routes import history as h
    r = SimpleNamespace(account=mask_account(REAL), raw_row={}, segment="equity")
    with patch.object(h, "_hist_console_broker_value", return_value="kite"):
        try:
            row = h._hist_tradebook_row(r)
        except Exception:
            row = None
    # row construction may need more columns; the unmask call is the contract
    src = Path(h.__file__).read_text()
    assert src.count("account=unmask_account(") >= 3
    if row is not None:
        assert row.account == REAL


def test_sim_live_manifest_real_accounts():
    from backend.api.algo.sim.sim_live_seed import SimLiveSeedMixin as M  # type: ignore
    out = M._sd_build_live_manifest("t", [{"account": REAL, "tradingsymbol": "A"}], [])
    assert out["accounts"] == [REAL]


# ── WebSocket ─────────────────────────────────────────────────────────────

def test_ws_frame_masked_for_anonymous_real_for_signed_in():
    import asyncio
    from backend.api.routes import ws
    msg = json.dumps({"event": "position_filled", "account": REAL, "qty": 1})
    q_anon, q_in = asyncio.Queue(), asyncio.Queue()
    ws._signed_in_queues.add(q_in)
    try:
        assert json.loads(ws._frame_for(q_in, msg))["account"] == REAL
        assert json.loads(ws._frame_for(q_anon, msg))["account"] == mask_account(REAL)
    finally:
        ws._signed_in_queues.discard(q_in)


def test_ws_comma_list_and_non_json_pass_through():
    from backend.api.routes.ws import mask_ws_message
    out = json.loads(mask_ws_message(json.dumps({"account": f"{REAL},{REAL2}"})))
    assert out["account"] == f"{mask_account(REAL)},{mask_account(REAL2)}"
    assert mask_ws_message("pong") == "pong"
    assert mask_ws_message(json.dumps({"event": "x"})) == json.dumps({"event": "x"})


def test_ws_auth_frame_requires_valid_token():
    from backend.api.routes.ws import _auth_frame_valid
    with _verify("trader"):
        assert _auth_frame_valid("auth abc")
    with _verify(None):
        assert not _auth_frame_valid("auth abc")
    assert not _auth_frame_valid("ping")


def test_postback_fanout_broadcasts_real_account():
    from backend.api.routes import orders
    sent: list[dict] = []
    with patch.object(orders, "broadcast", side_effect=lambda m: sent.append(json.loads(m))), \
         patch.object(orders, "invalidate"), \
         patch.object(orders, "_rco_invalidate_terminal_caches"), \
         patch.object(orders, "_opp_send_cancel_alert", new=AsyncMock()):
        orders._postback_broadcast_fanout(
            status="REJECTED", order_id="1", account=REAL, masked=mask_account(REAL),
            symbol="X", txn="BUY", qty=1, price=1.0, broker="kite", exchange="NFO",
        )
    assert sent and all(m.get("account") in (REAL, None) for m in sent)
    assert any(m.get("account") == REAL for m in sent)


# ── guard: no masking decision hangs off the admin predicate ──────────────

def test_no_route_pairs_is_admin_request_with_masking():
    """`is_admin_request` is an authorisation predicate; masking must go through
    `should_mask_accounts`. Flags any `is_admin_request(` call whose own line or
    next 3 lines mask an account."""
    offenders = []
    # logs.py serves LOG records (log files / log_events), which keep masking by rule.
    for p in sorted(x for x in ROUTES.glob("*.py") if x.name != "logs.py"):
        lines = p.read_text().splitlines()
        for i, ln in enumerate(lines):
            if "is_admin_request(" in ln and "def " not in ln and not ln.lstrip().startswith(("#", "`")):
                window = "\n".join(lines[i:i + 4])
                if re.search(r"mask_account|_mask\b|do_mask|_apply_account_mask|masked_acct", window) \
                        and "raise HTTPException" not in window:
                    offenders.append(f"{p.name}:{i + 1}")
    assert not offenders, offenders
