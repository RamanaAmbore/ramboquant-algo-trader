"""Behaviour tests for the order-priority wrap on order-request broker calls.

The source-pattern guard (`test_order_priority_wiring_2026_12_31.py`) only
proves the wrap text is present. These tests run the real wrapped call sites
and check, for each one:

  * the broker receives exactly the arguments it received before the wrap;
  * the caller gets the same order id back;
  * broker errors reach the caller unchanged (or are converted exactly as the
    site did before the wrap);
  * the call runs at order priority (`is_order_priority()` is True inside the
    broker method, i.e. in the thread that would hit the throttle);
  * priority is not left set in the caller afterwards.

The broker is a recording stub injected at the seam each site already reads
(`_broker_for`, `get_broker`, `broker_apis.fetch_positions`). The live broker
layer is not exercised: a real broker cannot place or cancel orders in a test.
Database reads and writes at these sites go through a fake async session.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.brokers.priority import is_order_priority


class StubBroker:
    """Records every broker call with the priority seen inside the call."""

    account = "ACC1"
    broker_id = "zerodha_kite"

    def __init__(self, *, order_id="ORD-1", raises=None, orders=None):
        self.order_id = order_id
        self.raises = raises or {}
        self._orders = list(orders or [])
        self.calls: list[tuple[str, tuple, dict, bool]] = []

    def _rec(self, name, args, kwargs):
        self.calls.append((name, args, kwargs, is_order_priority()))
        if name in self.raises:
            raise self.raises[name]
        return self.order_id

    def translate_qty(self, exchange, qty, lot_size):
        return qty

    def place_order(self, *args, **kwargs):
        return self._rec("place_order", args, kwargs)

    def modify_order(self, *args, **kwargs):
        return self._rec("modify_order", args, kwargs)

    def cancel_order(self, *args, **kwargs):
        return self._rec("cancel_order", args, kwargs)

    def orders(self):
        self.calls.append(("orders", (), {}, is_order_priority()))
        if "orders" in self.raises:
            raise self.raises["orders"]
        return list(self._orders)

    def calls_named(self, name):
        return [c for c in self.calls if c[0] == name]


class _FakeResult:
    def __init__(self, rows):
        self._rows = list(rows)

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


class _FakeSession:
    def __init__(self, rows):
        self._rows = rows
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, _stmt):
        return _FakeResult(self._rows)

    async def commit(self):
        self.committed = True


def _fake_async_session(rows=()):
    """Factory matching `async_session()` used as an async context manager."""
    return lambda: _FakeSession(rows)


@pytest.fixture
def patch_db(monkeypatch):
    """Route every DB session at the fake, with no rows by default."""
    def _apply(rows=()):
        monkeypatch.setattr("backend.api.database.async_session", _fake_async_session(rows))
    _apply()
    return _apply


@pytest.fixture
def patch_lot(monkeypatch):
    async def _ls(exchange, symbol):
        return 1
    monkeypatch.setattr("backend.brokers.adapters.kite.get_lot_size", _ls)


def _assert_caller_not_high():
    assert not is_order_priority(), "priority leaked into the caller after the call"


# ---------------------------------------------------------------------------
# Single ticket placement (orders_place.py:_ticket_place_or_chase_live)
# ---------------------------------------------------------------------------

def _ticket_data(**over):
    base = dict(
        order_type="LIMIT", chase=False, price=101.5, trigger_price=None,
        exchange="NFO", product="MIS", variety="regular", intent=None,
        chase_aggressiveness=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_ticket_place_sends_same_args_and_returns_order_id(monkeypatch):
    from backend.api.routes.orders_place import _ticket_place_or_chase_live

    b = StubBroker(order_id="ORD-7")
    monkeypatch.setattr("backend.api.routes.orders_helpers._broker_for", lambda acct: b)

    order_id, chase_eligible = await _ticket_place_or_chase_live(
        _ticket_data(), "ACC1", "NIFTY26JAN24000CE", "BUY", 50, None, 50,
    )

    assert order_id == "ORD-7", f"expected broker order id ORD-7 but got {order_id!r}"
    assert chase_eligible is False, "a non-chase LIMIT ticket must not be chase-eligible"
    calls = b.calls_named("place_order")
    assert len(calls) == 1, f"expected one place_order call but got {len(calls)}"
    _, args, kwargs, _ = calls[0]
    assert args == (), f"place_order takes keyword args only, got positional {args}"
    assert kwargs == {
        "intent": None, "variety": "regular", "exchange": "NFO",
        "tradingsymbol": "NIFTY26JAN24000CE", "transaction_type": "BUY",
        "quantity": 50, "product": "MIS", "order_type": "LIMIT",
        "price": 101.5, "trigger_price": None, "validity": "DAY",
        "tag": "ramboq-ticket", "lot_size": 50,
    }, f"place_order kwargs changed by the wrap: {kwargs}"
    assert calls[0][3] is True, "place_order must run at order priority"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_ticket_place_live_algo_tag_is_kept(monkeypatch):
    from backend.api.routes.orders_place import _ticket_place_or_chase_live

    b = StubBroker()
    monkeypatch.setattr("backend.api.routes.orders_helpers._broker_for", lambda acct: b)

    await _ticket_place_or_chase_live(
        _ticket_data(), "ACC1", "NIFTY26JAN24000CE", "SELL", 25, 42, 25,
    )

    kwargs = b.calls_named("place_order")[0][2]
    assert kwargs["tag"] == "rq-42", f"expected tag rq-42 for live algo 42 but got {kwargs['tag']!r}"


@pytest.mark.asyncio
async def test_ticket_place_broker_error_reaches_caller_unchanged(monkeypatch):
    from backend.api.routes.orders_place import _ticket_place_or_chase_live

    b = StubBroker(raises={"place_order": RuntimeError("insufficient funds")})
    monkeypatch.setattr("backend.api.routes.orders_helpers._broker_for", lambda acct: b)

    with pytest.raises(RuntimeError, match="^insufficient funds$"):
        await _ticket_place_or_chase_live(
            _ticket_data(), "ACC1", "NIFTY26JAN24000CE", "BUY", 50, None, 50,
        )
    assert b.calls_named("place_order")[0][3] is True, "the failing call must still run at order priority"
    _assert_caller_not_high()


# ---------------------------------------------------------------------------
# Auto take-profit arm (orders_place.py:_opp_arm_tp_live_place)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tp_arm_places_limit_close_and_returns_placed(monkeypatch, patch_db, patch_lot):
    from backend.api.routes.orders_place import _opp_arm_tp_live_place

    b = StubBroker(order_id="TP-9")
    monkeypatch.setattr("backend.api.routes.orders_helpers._broker_for", lambda acct: b)
    patch_db()

    outcome = await _opp_arm_tp_live_place(
        tp_id=11, parent_row_id=3, parent_account="ACC1",
        parent_symbol="RELIANCE", parent_exchange="NSE",
        tp_side="SELL", qty=10, tp_price=2750.0, parent_product="CNC",
    )

    assert outcome == "placed", f"expected 'placed' but got {outcome!r}"
    calls = b.calls_named("place_order")
    assert len(calls) == 1, f"expected one place_order call but got {len(calls)}"
    _, args, kwargs, high = calls[0]
    assert args == (), f"place_order takes keyword args only, got positional {args}"
    assert kwargs == {
        "variety": "regular", "exchange": "NSE", "tradingsymbol": "RELIANCE",
        "transaction_type": "SELL", "quantity": 10, "product": "CNC",
        "order_type": "LIMIT", "price": 2750.0, "validity": "DAY",
        "tag": "rq-11", "intent": "close", "lot_size": 1,
    }, f"TP place_order kwargs changed by the wrap: {kwargs}"
    assert high is True, "the TP arm must run at order priority"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_tp_arm_broker_error_is_absorbed_as_failed(monkeypatch, patch_db, patch_lot):
    from backend.api.routes.orders_place import _opp_arm_tp_live_place

    b = StubBroker(raises={"place_order": RuntimeError("rate limited")})
    monkeypatch.setattr("backend.api.routes.orders_helpers._broker_for", lambda acct: b)
    patch_db()

    outcome = await _opp_arm_tp_live_place(
        tp_id=11, parent_row_id=3, parent_account="ACC1",
        parent_symbol="RELIANCE", parent_exchange="NSE",
        tp_side="SELL", qty=10, tp_price=2750.0, parent_product="CNC",
    )

    assert outcome == "failed", f"expected 'failed' (never raises) but got {outcome!r}"
    _assert_caller_not_high()


# ---------------------------------------------------------------------------
# Modify order route (routes/orders.py:OrdersController.modify_order)
# ---------------------------------------------------------------------------

def _modify_route_setup(monkeypatch, broker, *, order_meta=("NFO", "NIFTY26JAN24000CE")):
    from backend.api.routes import orders as orders_mod
    from backend.api.algo import actions_live

    monkeypatch.setattr(orders_mod, "is_admin_request", lambda request: True)
    monkeypatch.setattr(orders_mod, "_refuse_broker_mutation_on_dev", lambda what: None)
    monkeypatch.setattr(orders_mod, "_broker_for", lambda acct: broker)

    async def _meta(order_id):
        return order_meta

    monkeypatch.setattr(actions_live, "_al_modify_fetch_order_meta", _meta)

    async def _sync(*args, **kwargs):
        return None

    monkeypatch.setattr(
        "backend.api.routes.orders_modify_sync.sync_row_after_modify", _sync)


def _request():
    return SimpleNamespace(state=SimpleNamespace(is_demo=False))


@pytest.mark.asyncio
async def test_modify_route_sends_translated_args_and_returns_order_id(
    monkeypatch, patch_db, patch_lot,
):
    from backend.api.routes.orders import OrdersController
    from backend.api.schemas import ModifyOrderRequest

    b = StubBroker(order_id="OID-9")
    _modify_route_setup(monkeypatch, b)
    patch_db()

    data = ModifyOrderRequest(account="ACC1", variety="regular", quantity=50, price=101.0)
    resp = await OrdersController.modify_order.fn(None, "OID-9", data, _request())

    assert resp.order_id == "OID-9", f"expected order id OID-9 back but got {resp.order_id!r}"
    calls = b.calls_named("modify_order")
    assert len(calls) == 1, f"expected one modify_order call but got {len(calls)}"
    _, args, kwargs, high = calls[0]
    assert args == ("OID-9",), f"order id must stay the first positional arg, got {args}"
    assert kwargs == {"variety": "regular", "quantity": 50, "price": 101.0}, (
        f"modify_order kwargs changed by the wrap: {kwargs}"
    )
    assert high is True, "modify must run at order priority"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_modify_route_broker_error_becomes_400(monkeypatch, patch_db, patch_lot):
    from backend.api.routes.orders import OrdersController
    from backend.api.schemas import ModifyOrderRequest

    b = StubBroker(raises={"modify_order": RuntimeError("price out of band")})
    _modify_route_setup(monkeypatch, b)
    patch_db()

    data = ModifyOrderRequest(account="ACC1", variety="regular", price=101.0)
    with pytest.raises(Exception) as ei:
        await OrdersController.modify_order.fn(None, "OID-9", data, _request())

    exc = ei.value
    status = getattr(exc, "status_code", None)
    assert status == 400, f"expected HTTP 400 but got {status} ({type(exc).__name__})"
    assert "price out of band" in str(getattr(exc, "detail", exc)), (
        f"broker error text must reach the caller, got {exc!r}"
    )
    assert b.calls_named("modify_order")[0][3] is True
    _assert_caller_not_high()


# ---------------------------------------------------------------------------
# Cancel order route (routes/orders.py:OrdersController.cancel_order)
# ---------------------------------------------------------------------------

def _cancel_route_setup(monkeypatch, broker):
    from backend.api.routes import orders as orders_mod
    from backend.api.algo import chase

    monkeypatch.setattr(orders_mod, "is_admin_request", lambda request: True)
    monkeypatch.setattr(orders_mod, "_refuse_broker_mutation_on_dev", lambda what: None)
    monkeypatch.setattr(orders_mod, "_broker_for", lambda acct: broker)
    monkeypatch.setattr(chase, "mark_killed", lambda oid: None)
    monkeypatch.setattr(chase, "mark_order_killed", lambda aid: None)


@pytest.mark.asyncio
async def test_cancel_route_passes_row_exchange_and_returns_order_id(monkeypatch, patch_db):
    from backend.api.routes.orders import OrdersController

    b = StubBroker(order_id="OID-3")
    _cancel_route_setup(monkeypatch, b)
    patch_db([SimpleNamespace(id=5, exchange="NFO")])

    resp = await OrdersController.cancel_order.fn(
        None, "OID-3", _request(), account="ACC1", variety="regular",
    )

    assert resp.order_id == "OID-3", f"expected OID-3 back but got {resp.order_id!r}"
    calls = b.calls_named("cancel_order")
    assert len(calls) == 1, f"expected one cancel_order call but got {len(calls)}"
    _, args, kwargs, high = calls[0]
    assert args == ("OID-3",), f"unexpected positional args {args}"
    assert kwargs == {"variety": "regular", "exchange": "NFO"}, (
        f"cancel kwargs changed by the wrap: {kwargs}"
    )
    assert high is True, "cancel must run at order priority"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_cancel_route_without_row_omits_exchange(monkeypatch, patch_db):
    from backend.api.routes.orders import OrdersController

    b = StubBroker()
    _cancel_route_setup(monkeypatch, b)
    patch_db([])

    await OrdersController.cancel_order.fn(
        None, "OID-3", _request(), account="ACC1", variety="regular",
    )

    kwargs = b.calls_named("cancel_order")[0][2]
    assert kwargs == {"variety": "regular"}, f"no row means no exchange kwarg, got {kwargs}"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_cancel_route_broker_error_becomes_400(monkeypatch, patch_db):
    from backend.api.routes.orders import OrdersController

    b = StubBroker(raises={"cancel_order": RuntimeError("order already cancelled")})
    _cancel_route_setup(monkeypatch, b)
    patch_db([])

    with pytest.raises(Exception) as ei:
        await OrdersController.cancel_order.fn(
            None, "OID-3", _request(), account="ACC1", variety="regular",
        )

    status = getattr(ei.value, "status_code", None)
    assert status == 400, f"expected HTTP 400 but got {status}"
    assert b.calls_named("cancel_order")[0][3] is True
    _assert_caller_not_high()


# ---------------------------------------------------------------------------
# Kill of a live chase row (routes/orders.py:_rco_kill_live_mode)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_kill_live_cancels_at_order_priority_and_returns_empty(monkeypatch):
    from backend.api.routes.orders import _rco_kill_live_mode
    from backend.api.algo import chase

    b = StubBroker()
    monkeypatch.setattr("backend.brokers.get_broker", lambda acct: b)
    monkeypatch.setattr(chase, "mark_killed", lambda oid: None)

    row = SimpleNamespace(account="ACC1", broker_order_id="KILL-1")
    err = await _rco_kill_live_mode(row)

    assert err == "", f"successful kill must return empty string, got {err!r}"
    calls = b.calls_named("cancel_order")
    assert len(calls) == 1, f"expected one cancel_order call but got {len(calls)}"
    assert calls[0][1] == ("KILL-1",) and calls[0][2] == {"variety": "regular"}, (
        f"kill cancel args changed by the wrap: {calls[0][1:3]}"
    )
    assert calls[0][3] is True, "kill cancel must run at order priority"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_kill_live_broker_error_is_returned_as_text(monkeypatch):
    from backend.api.routes.orders import _rco_kill_live_mode
    from backend.api.algo import chase

    b = StubBroker(raises={"cancel_order": RuntimeError("exchange closed")})
    monkeypatch.setattr("backend.brokers.get_broker", lambda acct: b)
    monkeypatch.setattr(chase, "mark_killed", lambda oid: None)

    row = SimpleNamespace(account="ACC1", broker_order_id="KILL-1")
    err = await _rco_kill_live_mode(row)

    assert err == "broker cancel failed: exchange closed", f"unexpected kill error text {err!r}"
    _assert_caller_not_high()


# ---------------------------------------------------------------------------
# Agent modify / cancel (algo/actions_live.py)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_agent_modify_sends_translated_qty_and_priority(monkeypatch, patch_db, patch_lot):
    from backend.api.algo import actions_live

    b = StubBroker()
    monkeypatch.setattr("backend.brokers.get_broker", lambda acct: b)

    async def _meta(order_id):
        return ("NFO", "NIFTY26JAN24000CE")

    rejects = []

    async def _reject(order_id, e):
        rejects.append((order_id, e))

    monkeypatch.setattr(actions_live, "_al_modify_fetch_order_meta", _meta)
    monkeypatch.setattr(actions_live, "_al_modify_write_reject", _reject)

    await actions_live._action_live_modify_order(
        None, {},
        {"account": "ACC1", "broker_order_id": "AG-5", "variety": "regular",
         "new_price": 99.5, "new_qty": 50},
    )

    calls = b.calls_named("modify_order")
    assert len(calls) == 1, f"expected one modify_order call but got {len(calls)}"
    _, args, kwargs, high = calls[0]
    assert args == ("AG-5",), f"unexpected positional args {args}"
    assert kwargs == {"variety": "regular", "price": 99.5, "quantity": 50, "exchange": "NFO"}, (
        f"agent modify kwargs changed by the wrap: {kwargs}"
    )
    assert high is True, "agent modify must run at order priority"
    assert rejects == [], "a successful modify must not write a reject"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_agent_modify_error_is_recorded_and_reraised(monkeypatch, patch_lot):
    from backend.api.algo import actions_live

    b = StubBroker(raises={"modify_order": RuntimeError("broker timeout")})
    monkeypatch.setattr("backend.brokers.get_broker", lambda acct: b)

    async def _meta(order_id):
        return ("NFO", "NIFTY26JAN24000CE")

    rejects = []

    async def _reject(order_id, e):
        rejects.append((order_id, str(e)))

    monkeypatch.setattr(actions_live, "_al_modify_fetch_order_meta", _meta)
    monkeypatch.setattr(actions_live, "_al_modify_write_reject", _reject)

    with pytest.raises(RuntimeError, match="^broker timeout$"):
        await actions_live._action_live_modify_order(
            None, {},
            {"account": "ACC1", "broker_order_id": "AG-5", "new_price": 99.5},
        )

    assert rejects == [("AG-5", "broker timeout")], f"reject record wrong: {rejects}"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_agent_cancel_marks_killed_cancels_at_priority_and_marks_cancelled(
    monkeypatch, patch_db,
):
    from backend.api.algo import actions_live, chase

    b = StubBroker()
    monkeypatch.setattr("backend.brokers.get_broker", lambda acct: b)
    killed = []
    monkeypatch.setattr(chase, "mark_killed", lambda oid: killed.append(oid))
    row = SimpleNamespace(id=8, status="OPEN", detail="")
    patch_db([row])

    await actions_live._action_live_cancel_order(
        SimpleNamespace(slug="ag1"), {},
        {"account": "ACC1", "broker_order_id": "AG-6", "variety": "regular"},
    )

    assert killed == ["AG-6"], f"chase must see the kill before the broker call, got {killed}"
    calls = b.calls_named("cancel_order")
    assert len(calls) == 1, f"expected one cancel_order call but got {len(calls)}"
    assert calls[0][1] == ("AG-6",) and calls[0][2] == {"variety": "regular"}, (
        f"agent cancel args changed by the wrap: {calls[0][1:3]}"
    )
    assert calls[0][3] is True, "agent cancel must run at order priority"
    assert row.status == "CANCELLED", f"row must be CANCELLED, got {row.status!r}"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_agent_cancel_broker_error_propagates_and_keeps_kill_mark(monkeypatch, patch_db):
    from backend.api.algo import actions_live, chase

    b = StubBroker(raises={"cancel_order": RuntimeError("cancel rejected")})
    monkeypatch.setattr("backend.brokers.get_broker", lambda acct: b)
    killed = []
    monkeypatch.setattr(chase, "mark_killed", lambda oid: killed.append(oid))
    row = SimpleNamespace(id=8, status="OPEN", detail="")
    patch_db([row])

    with pytest.raises(RuntimeError, match="^cancel rejected$"):
        await actions_live._action_live_cancel_order(
            SimpleNamespace(slug="ag1"), {},
            {"account": "ACC1", "broker_order_id": "AG-6"},
        )

    assert killed == ["AG-6"], "kill mark must stay set even when the cancel fails"
    assert row.status == "OPEN", "a failed cancel must not mark the row CANCELLED"
    _assert_caller_not_high()


# ---------------------------------------------------------------------------
# Cancel-all for one account (algo/actions_live.py:_al_cancel_broker_orders)
# ---------------------------------------------------------------------------

_OPEN_BUY = {"order_id": "A1", "status": "OPEN", "tradingsymbol": "X",
             "transaction_type": "BUY", "variety": "regular"}
_DONE = {"order_id": "A2", "status": "COMPLETE", "tradingsymbol": "X",
         "transaction_type": "BUY", "variety": "regular"}


@pytest.mark.asyncio
async def test_cancel_all_cancels_only_open_orders_at_priority(monkeypatch):
    from backend.api.algo import actions_live, chase

    b = StubBroker(orders=[_OPEN_BUY, _DONE])
    monkeypatch.setattr(chase, "mark_killed", lambda oid: None)
    loop = asyncio.get_running_loop()

    cancelled, errors = await actions_live._al_cancel_broker_orders(b, "", loop)

    assert (cancelled, errors) == (1, 0), f"expected (1, 0) but got {(cancelled, errors)}"
    listing = b.calls_named("orders")
    assert listing and listing[0][3] is True, "order listing must run at order priority"
    cancels = b.calls_named("cancel_order")
    assert [c[1] for c in cancels] == [("A1",)], f"only A1 is open, cancelled: {[c[1] for c in cancels]}"
    assert cancels[0][2] == {"variety": "regular"}, f"cancel kwargs changed: {cancels[0][2]}"
    assert cancels[0][3] is True, "cancel-all cancel must run at order priority"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_cancel_all_counts_cancel_failure_as_error(monkeypatch):
    from backend.api.algo import actions_live, chase

    b = StubBroker(orders=[_OPEN_BUY], raises={"cancel_order": RuntimeError("nope")})
    monkeypatch.setattr(chase, "mark_killed", lambda oid: None)
    loop = asyncio.get_running_loop()

    cancelled, errors = await actions_live._al_cancel_broker_orders(b, "", loop)

    assert (cancelled, errors) == (0, 1), f"expected (0, 1) but got {(cancelled, errors)}"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_cancel_all_listing_failure_counts_as_error(monkeypatch):
    from backend.api.algo import actions_live, chase

    b = StubBroker(raises={"orders": RuntimeError("listing down")})
    monkeypatch.setattr(chase, "mark_killed", lambda oid: None)
    loop = asyncio.get_running_loop()

    cancelled, errors = await actions_live._al_cancel_broker_orders(b, "", loop)

    assert (cancelled, errors) == (0, 1), f"listing failure must count as one error, got {(cancelled, errors)}"
    assert b.calls_named("cancel_order") == [], "no cancel may be sent when the listing failed"
    _assert_caller_not_high()


# ---------------------------------------------------------------------------
# Held-release position reads (algo/order_release.py)
# ---------------------------------------------------------------------------

def _patch_positions(monkeypatch, net):
    from backend.api.algo import order_release
    from backend.brokers import broker_apis

    seen = []

    def _fetch(account):
        seen.append((account, is_order_priority()))
        return {"net": "df-stub"}

    monkeypatch.setattr(broker_apis, "fetch_positions", _fetch)
    monkeypatch.setattr(order_release, "_positions_data_unreliable", lambda dfs: False)
    monkeypatch.setattr(order_release, "_positions_net_rows_from_dfs", lambda dfs: [])
    monkeypatch.setattr(order_release, "_find_net_qty", lambda positions, sym, exch: net)
    return seen


@pytest.mark.asyncio
async def test_release_close_check_reads_positions_at_priority(monkeypatch):
    from backend.api.algo import order_release

    seen = _patch_positions(monkeypatch, net=10)

    ok, reason, net = await order_release._verify_close_still_valid_with_net(
        "ACC1", "RELIANCE", "NSE", "SELL", 10,
    )

    assert (ok, reason, net) == (True, "ok", 10), f"expected a passing close check but got {(ok, reason, net)}"
    assert seen == [("ACC1", True)], f"position read args or priority wrong: {seen}"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_release_position_verify_reads_account_at_priority(monkeypatch):
    from backend.api.algo import order_release

    seen = _patch_positions(monkeypatch, net=-4)
    row = SimpleNamespace(account="ACC2", symbol="SBIN", exchange="NSE",
                          transaction_type="BUY", quantity=4)

    result = await order_release._release_verify_position(None, row, 77, "operator")

    assert result is None, f"a matching position must let release proceed (None), got {result!r}"
    assert seen == [("ACC2", True)], f"position read args or priority wrong: {seen}"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_release_position_read_error_fails_closed(monkeypatch):
    from backend.api.algo import order_release
    from backend.brokers import broker_apis

    def _boom(account):
        raise RuntimeError("fetch down")

    monkeypatch.setattr(broker_apis, "fetch_positions", _boom)
    ok, reason, net = await order_release._verify_close_still_valid_with_net(
        "ACC1", "RELIANCE", "NSE", "SELL", 10,
    )

    assert ok is False and net is None, f"a failed read must fail closed, got {(ok, reason, net)}"
    assert "fetch down" in reason, f"reason must carry the read error, got {reason!r}"
    _assert_caller_not_high()


# ---------------------------------------------------------------------------
# Basket live leg (routes/orders_basket.py:basket_order_handler, non-chase)
# ---------------------------------------------------------------------------

class _BasketSession(_FakeSession):
    """Fake session that assigns an id to each AlgoOrder added (pre-persist)."""

    next_id = 100

    def add(self, obj):
        _BasketSession.next_id += 1
        obj.id = _BasketSession.next_id
        self._rows.append(obj)


@pytest.fixture
def basket_env(monkeypatch):
    """Patch every gate and DB seam around the live non-chase leg branch.

    The leg itself reaches the broker through the real `order_to_thread`
    wrap; only the surrounding checks (scope, HALT, listing, session, preflight
    and the pre-persist row) are stubbed.
    """
    from backend.api.routes import orders_basket as bk

    async def _noop(*args, **kwargs):
        return None

    async def _true(*args, **kwargs):
        return True

    async def _ls(exchange, symbol):
        return 1

    async def _listed(exchange, symbol):
        return "listed"

    async def _identity_align(exchange, symbol, price):
        return price

    async def _preflight(*args, **kwargs):
        return {"ok": True, "blocked": []}

    seeded = []

    async def _seed(order_row_id, broker_order_id):
        seeded.append((order_row_id, broker_order_id))

    monkeypatch.setattr(bk, "_bk_validate_strategy_scope", _noop)
    monkeypatch.setattr(bk, "_bk_validate_account_scope", _noop)
    monkeypatch.setattr(bk, "_bk_log_request", lambda data, request: None)
    monkeypatch.setattr(bk, "confirm_basket", _noop)
    monkeypatch.setattr(bk, "_ticket_seed_broker_order_id", _seed)
    monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
    monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", _noop)
    monkeypatch.setattr("backend.shared.helpers.settings.get_bool", lambda key, default=False: False)
    monkeypatch.setattr("backend.brokers.registry._loaded_accounts", lambda: {"ACC1"})
    monkeypatch.setattr("backend.brokers.adapters.kite.get_lot_size", _ls)
    monkeypatch.setattr("backend.brokers.adapters.kite.instrument_listing_status", _listed)
    monkeypatch.setattr("backend.api.routes.orders_helpers._align_price_to_tick", _identity_align)
    monkeypatch.setattr("backend.api.algo.actions.run_preflight", _preflight)
    monkeypatch.setattr("backend.api.algo.agent_engine._symbol_exchange_open", lambda *a, **k: True)
    monkeypatch.setattr("backend.api.algo.agent_engine._build_now_ctx", lambda: None)
    monkeypatch.setattr("backend.api.algo.agent_engine._prewarm_special_sessions_for_exchange", _noop)
    monkeypatch.setattr("backend.api.cache.invalidate", lambda *a, **k: None)
    monkeypatch.setattr("backend.api.database.async_session", lambda: _BasketSession([]))
    return SimpleNamespace(bk=bk, seeded=seeded, monkeypatch=monkeypatch)


def _basket_request(**leg_over):
    from backend.api.schemas import BasketGroup, BasketLeg, BasketOrderRequest

    leg = dict(
        tradingsymbol="RELIANCE", exchange="NSE", transaction_type="BUY",
        quantity=10, price=2500.0, product="CNC", order_type="LIMIT",
        chase=False, variety="regular",
    )
    leg.update(leg_over)
    return BasketOrderRequest(
        groups=[BasketGroup(account="ACC1", legs=[BasketLeg(**leg)])],
        mode="live",
    )


@pytest.mark.asyncio
async def test_basket_live_leg_places_at_priority_with_same_args(basket_env):
    b = StubBroker(order_id="BK-1")
    basket_env.bk._broker_for = lambda acct: b

    resp = await basket_env.bk.basket_order_handler(_basket_request(), _request())

    result = resp.groups[0].results[0]
    assert result.status == "OPEN", f"live leg must be OPEN, got {result.status!r} ({result.error})"
    assert result.order_id == "BK-1", f"expected broker order id BK-1 but got {result.order_id!r}"
    calls = b.calls_named("place_order")
    assert len(calls) == 1, f"expected one place_order call but got {len(calls)}"
    _, args, kwargs, high = calls[0]
    assert args == (), f"place_order takes keyword args only, got positional {args}"
    assert kwargs == {
        "variety": "regular", "exchange": "NSE", "tradingsymbol": "RELIANCE",
        "transaction_type": "BUY", "quantity": 10, "product": "CNC",
        "order_type": "LIMIT", "price": 2500.0, "trigger_price": 0.0,
        "validity": "DAY", "tag": "rq-101", "intent": None,
    }, f"basket place_order kwargs changed by the wrap: {kwargs}"
    assert high is True, "basket leg must run at order priority"
    assert basket_env.seeded == [(101, "BK-1")], f"broker id must be seeded onto the row: {basket_env.seeded}"
    _assert_caller_not_high()


@pytest.mark.asyncio
async def test_basket_live_leg_broker_error_becomes_leg_error(basket_env):
    b = StubBroker(raises={"place_order": RuntimeError("margin short")})
    basket_env.bk._broker_for = lambda acct: b

    resp = await basket_env.bk.basket_order_handler(_basket_request(), _request())

    result = resp.groups[0].results[0]
    assert result.order_id is None, f"a failed leg must have no order id, got {result.order_id!r}"
    assert "margin short" in (result.error or ""), f"broker error must reach the leg result, got {result.error!r}"
    assert b.calls_named("place_order")[0][3] is True
    _assert_caller_not_high()
