"""Limited viewers (not signed in: demo / anonymous / unverifiable token) never
receive raw broker payloads, account codes or client ids; a signed-in viewer's
responses are unchanged. All ids here are invented.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.testing import TestClient

from backend.api.middleware import viewer_payload as vp
from backend.shared.helpers.utils import register_accounts

ACCT = "QX0001"          # registered
ACCT2 = "QY0002"         # not registered
CLIENT = "9900000001"
SECRETS = (ACCT, ACCT2, CLIENT, ACCT.lower(), "_raw", "rawfundsmarker")
NOW = datetime(2026, 1, 5, 10, 0, tzinfo=timezone.utc)

DETAIL = json.dumps({
    "matches": [{
        "account": ACCT, "scope": f"funds {ACCT}", "symbol": "GOLD26JANFUT",
        "row": {"dhanClientId": CLIENT, "client_id": int(CLIENT), "available": 10.5,
                "_raw": {"dhanClientId": CLIENT, "note": "rawfundsmarker"}},
    }],
    "by_account": {ACCT2: 1},
    "error": f"Invalid dhanClientId: {CLIENT} for {ACCT.lower()}",
    "embedded": json.dumps({"ucc": CLIENT, "raw_response": {"a": "rawfundsmarker"}}),
    "repr": f"failed {{'dhanClientId': '{CLIENT}'}}",
})
TRUNCATED = DETAIL[:200]
MESSAGE = f"rejected for {ACCT2} (client id {CLIENT}) " + json.dumps({"_raw": {"id": CLIENT}})


def _event(i, detail):
    return SimpleNamespace(
        id=i, agent_id=1, event_type="triggered", trigger_condition=f"funds {ACCT} below 0",
        detail=detail, timestamp=NOW, sim_mode=False,
    )


EVENTS = [_event(1, DETAIL), _event(2, TRUNCATED), _event(3, "[telegram] sent")]
ORDER_EVENT = SimpleNamespace(
    id=1, order_id=7, ts=NOW, kind="postback", message=MESSAGE, payload_json=DETAIL)


def _result(rows, scalar=None):
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    result.scalar_one_or_none.return_value = scalar
    result.all.return_value = rows
    return result


def _session(*results):
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = AsyncMock(side_effect=list(results))
    return session


@pytest.fixture(autouse=True)
def _registry():
    register_accounts([ACCT])
    yield
    register_accounts([])


@contextmanager
def _as(role: str | None):
    """Headers for `role` (None = anonymous demo), with token checks patched."""
    if role is None:
        yield {}
        return

    async def _jwt(connection, handler):
        connection.state.token_payload = {"role": role, "sub": "u"}

    with patch("backend.api.routes.auth.verify_token", return_value={"role": role, "sub": "u"}), \
         patch("backend.api.auth_guard.jwt_guard", new=_jwt):
        yield {"Authorization": "Bearer t"}


def _assert_clean(body: str):
    for secret in SECRETS:
        assert secret not in body, secret


# ── real routes ───────────────────────────────────────────────────────────

AGENT = SimpleNamespace(id=1, slug="loss-x", name="Loss X")


def _routes():
    unified = lambda: (_session(_result([(ORDER_EVENT, ACCT, "live")]),
                                _result([(e, "loss-x") for e in EVENTS])),)
    return {
        "agent_events": ("get", "/api/agents/loss-x/events", None, "backend.api.routes.agents.async_session",
                         lambda: (_session(_result([], AGENT), _result(EVENTS)),)),
        "agent_recent": ("get", "/api/agents/events/recent", None, "backend.api.routes.agents.async_session",
                         lambda: (_session(_result(EVENTS)),)),
        "unified_log": ("get", "/api/logs/unified", None, "backend.api.routes.logs.async_session", unified),
        "order_events": ("get", "/api/orders/7/events", None, "backend.api.database.async_session",
                         lambda: (_session(_result([ORDER_EVENT])),)),
        "recent_order_events": ("get", "/api/orders/events/recent?status=all", None,
                                "backend.api.database.async_session",
                                lambda: (_session(_result([ORDER_EVENT])),)),
    }


async def _call(client, name, headers):
    method, url, body, target, sessions = _routes()[name]
    with patch(target, side_effect=list(sessions())):
        kwargs = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        return await getattr(client, method)(url, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(_routes()))
async def test_demo_response_has_no_ids_or_raw_payload(async_client, name):
    with _as(None) as headers:
        resp = await _call(async_client, name, headers)
    assert resp.status_code in (200, 201), resp.text
    _assert_clean(resp.text)


@pytest.mark.asyncio
async def test_demo_rows_keep_usable_values_and_withhold_truncated_json(async_client):
    with _as(None) as headers:
        rows = (await _call(async_client, "agent_recent", headers)).json()
    detail = json.loads(rows[0]["detail"])
    match = detail["matches"][0]
    assert match["symbol"] == "GOLD26JANFUT" and match["row"]["available"] == 10.5
    assert match["account"].endswith("####") and match["row"]["client_id"] == "####"
    assert rows[1]["detail"] == ""
    assert rows[2]["detail"] == "[telegram] sent"


@pytest.mark.asyncio
async def test_unverifiable_token_is_limited(async_client):
    with patch("backend.api.routes.auth.verify_token", return_value=None):
        resp = await _call(async_client, "unified_log", {"Authorization": "Bearer junk"})
    assert resp.status_code == 200, resp.text
    _assert_clean(resp.text)


@pytest.mark.asyncio
@pytest.mark.parametrize("role,name", [
    *[("designated", n) for n in ("agent_events", "agent_recent", "order_events",
                                  "recent_order_events", "unified_log")],
    ("partner", "order_events"), ("partner", "recent_order_events"),
])
async def test_signed_in_view_is_unchanged(async_client, role, name):
    with _as(role) as headers:
        resp = await _call(async_client, name, headers)
    assert resp.status_code == 200, resp.text
    values = [r.get("payload_json") or r.get("detail") or r.get("message") for r in resp.json()]
    assert DETAIL in values
    assert CLIENT in resp.text and "rawfundsmarker" in resp.text


@pytest.mark.asyncio
async def test_demo_cannot_probe_real_ids_with_the_account_filter(async_client):
    for probe in (ACCT, CLIENT, ACCT[:3]):
        with _as(None) as headers, patch(
            "backend.api.routes.logs.async_session",
            side_effect=[_session(_result([(ORDER_EVENT, ACCT, "live")]), _result([]))],
        ):
            resp = await async_client.get(f"/api/logs/unified?accounts={probe}", headers=headers)
        assert resp.json() == [], probe


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["partner", "trader", "risk", "designated"])
async def test_privileged_real_id_filter_still_returns_the_row(async_client, role):
    with _as(role) as headers, patch(
        "backend.api.routes.logs.async_session",
        side_effect=[_session(_result([(ORDER_EVENT, ACCT, "live")]), _result([]))],
    ):
        resp = await async_client.get(f"/api/logs/unified?accounts={ACCT}", headers=headers)
    assert len(resp.json()) == 1, resp.text


@pytest.mark.asyncio
async def test_doubled_slash_path_is_not_a_way_around(async_client):
    with _as(None) as headers, patch("backend.api.routes.agents.async_session",
                                     return_value=_session(_result(EVENTS))):
        resp = await async_client.get("http://testserver.local//api/agents/events/recent", headers=headers)
    if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("application/json"):
        _assert_clean(resp.text)


def test_instrument_names_survive_and_account_codes_do_not():
    keep = "NIFTY50 NIFTYNXT50 GOLD26JANFUT NIFTY2610525000CE"
    assert vp.redact({"note": keep})["note"] == keep
    assert vp.redact({"user_id": 12})["user_id"] == 12
    assert ACCT2 not in vp.redact({"note": ACCT2})["note"]


@pytest.mark.asyncio
async def test_demo_messages_feed_is_masked(async_client):
    row = SimpleNamespace(
        id=1, created_at=NOW, level="error", tags=["order"], title=f"Order {ACCT}", body=MESSAGE,
        account=ACCT, symbol="X", data={"_raw": {"c": CLIENT}, "dhanClientId": CLIENT},
        retain_until=None,
    )
    with _as(None) as headers, patch("backend.api.routes.messages.async_session",
                                     return_value=_session(_result([row]))):
        resp = await async_client.get("/api/messages/", headers=headers)
    assert resp.status_code == 200, resp.text
    _assert_clean(resp.text)


@pytest.mark.asyncio
async def test_large_compressed_response_is_redacted(async_client):
    events = [_event(i, DETAIL) for i in range(40)]
    with _as(None) as headers, patch("backend.api.routes.agents.async_session",
                                     return_value=_session(_result(events))):
        resp = await async_client.get("/api/agents/events/recent",
                                      headers={"Accept-Encoding": "gzip"})
    assert resp.headers.get("content-encoding") == "gzip"
    assert len(resp.json()) == 40
    _assert_clean(resp.text)


@pytest.mark.asyncio
async def test_demo_console_output_is_masked(async_client):
    from backend.api.routes.agents import AgentController, InterpretResponse
    out = InterpretResponse(output=f"Last Error: {MESSAGE}\nActions: {json.dumps([{'account': ACCT}])}")
    with _as(None) as headers, patch.object(
            AgentController, "_age_interpret_dispatch", new=AsyncMock(return_value=out)):
        resp = await async_client.post("/api/agents/interpret", json={"command": "agent status x"},
                                       headers=headers)
    assert resp.status_code in (200, 201), resp.text
    assert "Last Error" in resp.text
    _assert_clean(resp.text)


@pytest.mark.asyncio
async def test_demo_error_response_is_masked_too(async_client):
    from litestar.exceptions import HTTPException

    from backend.api.routes.agents import AgentController
    boom = AsyncMock(side_effect=HTTPException(status_code=400, detail=MESSAGE))
    with _as(None) as headers, patch.object(AgentController, "_age_interpret_dispatch", new=boom):
        resp = await async_client.post("/api/agents/interpret", json={"command": "agent status x"},
                                       headers=headers)
    assert resp.status_code == 400 and "rejected" in resp.text, resp.text
    _assert_clean(resp.text)


@pytest.mark.asyncio
async def test_demo_strategy_lots_and_nav_accounts_are_masked(async_client):
    lot = SimpleNamespace(
        id=1, strategy_id=1, open_order_id=1, account=ACCT, symbol="X", exchange="NFO", side="BUY",
        qty=1, remaining_qty=1, open_price=1.0, close_price=None, realized_pnl=0.0,
        opened_at=NOW, closed_at=None,
    )
    count = MagicMock()
    count.scalar_one.return_value = 1
    nav = SimpleNamespace(
        as_of_date=NOW.date(), nav=1.0, cash_total=1.0, positions_mtm=0.0, holdings_mtm=0.0,
        accounts_snapshot=[ACCT, ACCT2], note=f"estimated for {ACCT2}",
    )
    with _as(None) as headers:
        with patch("backend.api.routes.strategies.async_session",
                   return_value=_session(count, count)), \
             patch("backend.api.algo.lot_ledger.list_lots_for_strategy",
                   new=AsyncMock(return_value=[lot])):
            lots = await async_client.get("/api/strategies/1/lots", headers=headers)
        with patch("backend.api.routes.nav.async_session", return_value=_session(_result([nav]))):
            latest = await async_client.get("/api/nav/latest", headers=headers)
    for resp in (lots, latest):
        assert resp.status_code == 200, resp.text
        _assert_clean(resp.text)


# ── websockets (real handlers) ────────────────────────────────────────────

FRAME = {"event": "agent_inapp_notify", "slug": "loss-x", "account": ACCT,
         "detail": json.loads(DETAIL), "status_message": MESSAGE}


@pytest.mark.parametrize("path", ["/ws/algo", "/ws/performance"])
@pytest.mark.parametrize("role", [None, "partner", "designated"])
def test_websocket_frames_follow_the_viewer(app, path, role):
    from backend.api.routes import algo, ws

    def _push():
        if path == "/ws/algo":
            algo._broadcast_event("agent_inapp_notify", {k: v for k, v in FRAME.items() if k != "event"})
        else:
            ws.broadcast(json.dumps(FRAME))

    with _as(role) as headers, patch.object(algo.algo_event_queue, "enqueue_nowait"):
        with TestClient(app=app) as client, client.websocket_connect(path) as sock:
            if headers:
                sock.send_text("auth t")
            sock.send_text("ping")
            assert sock.receive_text(timeout=5) == "pong"
            client.blocking_portal.call(_push)
            body = sock.receive_text(timeout=5)
    if role:
        assert json.loads(body) == FRAME
    else:
        _assert_clean(body)


# ── the redactor itself ───────────────────────────────────────────────────

def test_redact_does_not_mutate_and_is_idempotent():
    source = {"account": ACCT, "nested": [{"_raw": {"x": 1}}]}
    once = vp.redact(source)
    assert source == {"account": ACCT, "nested": [{"_raw": {"x": 1}}]}
    assert vp.redact(once) == once and once["nested"] == [{}]


@pytest.mark.parametrize("key", ["payload_json", "hold_json"])
def test_unparseable_json_column_is_withheld(key):
    assert vp.redact({key: f"not json {CLIENT}"})[key] is None


def test_unreadable_response_is_withheld():
    import asyncio
    sent = []

    async def _send(message):
        sent.append(message)

    async def _run():
        redactor = vp._JsonRedactor(_send)
        await redactor({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
        await redactor({"type": "http.response.body", "body": b"{" + CLIENT.encode()})

    asyncio.run(_run())
    assert sent[0]["status"] == 500
    assert CLIENT.encode() not in sent[1]["body"]
