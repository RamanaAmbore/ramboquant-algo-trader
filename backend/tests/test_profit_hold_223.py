"""#223: close short options at 75% profit, held for the operator first.

No test here places an order: the broker, the order rows and the alert sink are
fakes, and the network guard of conftest is on.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from backend.api.algo import actions as actions_mod
from backend.api.algo import agent_engine

_SLUG = "exit-tp-short-option"
_OLD_SLUG = "exit-tp-short-option-90"
_SYM = "NIFTY26NOV24000CE"
_NOW = datetime(2026, 11, 8, 11, 0, tzinfo=timezone.utc)
_COND_90 = {"op": ">=", "scope": "positions.any_symbol",
            "metric": "short_option_gain_from_entry_pct", "value": 90}
_COND_75 = {**_COND_90, "value": 75}
_ROW_PARAMS = {"account": {"$row": "account_id"}, "symbol": {"$row": "symbol"},
               "exchange": {"$row": "exchange"}}


@pytest.fixture(autouse=True)
def _position_free(position_free):
    """No order table here: the #224 position gate reports free."""


def _spec():
    return next(a for a in agent_engine.BUILTIN_AGENTS if a["slug"] == _SLUG)


def _agent(**kw):
    base = dict(id=7, slug=_SLUG, name="x", require_release=True,
                release_timeout_minutes=None, conditions=_COND_75,
                actions=_spec()["actions"], status="active")
    base.update(kw)
    return SimpleNamespace(**base)


# ── Spec ─────────────────────────────────────────────────────────────

def test_spec_is_the_75_agent_with_auto_release_off():
    spec = _spec()
    assert spec["conditions"] == _COND_75
    assert spec["status"] == "active"
    assert spec.get("release_timeout_minutes") is None
    assert spec["actions"] == [{"type": "close_position", "params": {
        **_ROW_PARAMS, "autorelease": False, "hold_min": 15}}]
    assert not [a for a in agent_engine.BUILTIN_AGENTS if a["slug"] == _OLD_SLUG]


def test_grammar_accepts_the_two_params():
    from backend.api.algo.grammar import get_action_params_schema
    from backend.api.routes.agents_validation import _age_validate_action_entries
    schema = get_action_params_schema("close_position")
    if schema:  # registry loaded in this process
        assert {"autorelease", "hold_min"} <= set(schema)
        _age_validate_action_entries(_spec()["actions"])


# ── Seed migration of the existing row ───────────────────────────────

def _row(**kw):
    base = dict(id=103, slug=_OLD_SLUG, name="Auto-close short option at 90% profit",
                description="old", conditions=dict(_COND_90), status="inactive",
                actions=[{"type": "close_position", "params": dict(_ROW_PARAMS)}],
                release_timeout_minutes=5)
    base.update(kw)
    return SimpleNamespace(**base)


class _Session:
    def __init__(self, rows):
        self.rows = rows
        self.flushed = 0

    async def execute(self, stmt):
        slug = list(stmt.compile().params.values())[0]
        found = next((r for r in self.rows if r.slug == slug), None)
        return SimpleNamespace(scalar_one_or_none=lambda: found)

    async def flush(self):
        self.flushed += 1


async def _migrate(rows):
    from backend.api.algo.agent_engine_seed_sync import _ae_rename_profit_exit_agent
    await _ae_rename_profit_exit_agent(_Session(rows), agent_engine.BUILTIN_AGENTS)


@pytest.mark.asyncio
async def test_stock_row_gets_new_values_in_place():
    row = _row()
    await _migrate([row])
    assert (row.id, row.slug) == (103, _SLUG)
    assert row.conditions == _COND_75
    assert row.actions == _spec()["actions"]
    assert row.status == "active"
    assert row.release_timeout_minutes is None
    assert row.name == _spec()["name"] and row.description == _spec()["description"]


@pytest.mark.asyncio
async def test_operator_edited_row_is_renamed_only():
    cond = {**_COND_90, "value": 80}
    row = _row(conditions=dict(cond))
    await _migrate([row])
    assert row.slug == _SLUG
    assert row.conditions == cond
    assert row.status == "inactive" and row.release_timeout_minutes == 5


@pytest.mark.asyncio
async def test_later_edit_back_to_90_is_not_overridden():
    row = _row(slug=_SLUG)  # already migrated, operator set 90 and turned it off
    await _migrate([row])
    assert row.conditions == _COND_90 and row.status == "inactive"


@pytest.mark.asyncio
async def test_seed_agents_runs_the_rename_before_the_per_slug_lookup():
    import inspect
    src = inspect.getsource(agent_engine.seed_agents)
    assert src.index("_ae_rename_profit_exit_agent") < src.index("for agent_def in")


# ── Auto release switch and alert text ───────────────────────────────

@pytest.mark.parametrize("params,expected", [
    ({"autorelease": False, "hold_min": 15}, None),
    ({"autorelease": True, "hold_min": 15}, 15),
    ({"autorelease": "false"}, None),
    ({"autorelease": True}, 15),
    ({"autorelease": True, "hold_min": 0}, 15),
])
def test_release_minutes_with_params(params, expected):
    from backend.api.algo.profit_hold import release_minutes
    assert release_minutes(_agent(release_timeout_minutes=5), params) == expected


def test_release_minutes_without_params_is_unchanged():
    from backend.api.algo.profit_hold import release_minutes
    assert release_minutes(_agent(release_timeout_minutes=5), {}) == 5
    assert release_minutes(_agent(), {}) is None


@pytest.mark.parametrize("auto,word", [(False, "OFF"), (True, "ON")])
def test_alert_texts_state_15_minutes_and_the_switch(auto, word):
    from backend.api.algo.agent_engine_rich_alert import _v2_exit_tp_short_option_enrichment
    from backend.api.algo.profit_hold import hold_window_text
    params = {"autorelease": auto, "hold_min": 15}
    agent = _agent(actions=[{"type": "close_position", "params": params}])
    for text in (hold_window_text(agent, params),
                 _v2_exit_tp_short_option_enrichment(agent, [], None)):
        assert "15 minutes" in text and f"Auto release is {word}" in text, text


@pytest.mark.asyncio
@pytest.mark.parametrize("auto", [False, True])
async def test_staging_passes_the_deadline_only_with_auto_release_on(auto):
    from backend.api.algo import actions_live
    rec = AsyncMock(return_value=11)
    alert = AsyncMock()
    before = datetime.now(timezone.utc)
    with patch.object(actions_live, "_al_close_resolve_position",
                      AsyncMock(return_value=("BUY", 50, "NRML"))), \
         patch.object(actions_live, "_al_agent_close_recently_cancelled_this_session",
                      AsyncMock(return_value=False)), \
         patch.object(actions_live, "_al_find_held_agent_close", AsyncMock(return_value=None)), \
         patch.object(actions_live, "_al_send_agent_close_hold_alert", alert), \
         patch("backend.api.algo.order_inflight.position_busy",
               AsyncMock(return_value=None)), \
         patch("backend.api.algo.order_hold_gate.record_held_order", rec):
        await actions_live._al_maybe_stage_agent_close_hold(
            _agent(), {"account": "A1", "symbol": _SYM, "exchange": "NFO",
                       "autorelease": auto, "hold_min": 15}, {})
    deadline = rec.await_args.kwargs["auto_release_at"]
    if auto:
        assert timedelta(minutes=14) < deadline - before < timedelta(minutes=16)
    else:
        assert deadline is None
    assert f"Auto release is {'ON' if auto else 'OFF'}" in alert.await_args.args[-1]


@pytest.mark.asyncio
async def test_params_route_to_the_hold_even_without_require_release():
    stage = AsyncMock()
    with patch("backend.api.algo.actions_live._al_maybe_stage_agent_close_hold", stage), \
         patch("backend.api.algo.actions_live._action_live_close_position",
               AsyncMock()) as place:
        await actions_mod._dispatch_live_action(
            _agent(require_release=False), "close_position", {"autorelease": False}, {})
    stage.assert_awaited_once()
    place.assert_not_awaited()


# ── All matching legs in one cycle ───────────────────────────────────

@pytest.mark.asyncio
async def test_three_legs_of_one_account_are_all_staged_in_one_cycle():
    from backend.api.algo import actions_live
    symbols = ["NIFTY26NOV24000CE", "NIFTY26NOV23000PE", "NIFTY26NOV25000CE"]
    rows = [{"account": "A1", "account_id": "A1", "tradingsymbol": s, "symbol": s,
             "exchange": "NFO", "quantity": -50} for s in symbols]
    matches = [{"metric": "short_option_gain_from_entry_pct", "scope": "positions.any_symbol",
                "account": "A1", "op": ">=", "threshold": 75, "value": 80, "row": r}
               for r in rows]
    agent = agent_engine._ae_build_agent_row(_spec())
    agent.id = 7
    pending: list = []
    agent_engine._V2_LATCH.clear()
    agent_engine._cycle_maybe_buffer_fire(
        agent, matches, now=_NOW, bypass_suppression=False, bypass_schedule=True,
        sim_mode=False, alert_state={}, cfg={"cooldown_min": 30}, broadcast_fn=None,
        debounce_min=0, pending_dispatches=pending)
    rec = AsyncMock(return_value=11)
    ctx = {"now": _NOW, "sim_mode": False, "nse_open": True, "mcx_open": True,
           "alert_state": {}, "position_rows": rows}
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.shared.helpers.settings.get_bool", return_value=False), \
         patch("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=False)), \
         patch.object(actions_live, "_al_close_resolve_position",
                      AsyncMock(return_value=("BUY", 50, "NRML"))), \
         patch.object(actions_live, "_al_agent_close_recently_cancelled_this_session",
                      AsyncMock(return_value=False)), \
         patch.object(actions_live, "_al_find_held_agent_close", AsyncMock(return_value=None)), \
         patch.object(actions_live, "_al_send_agent_close_hold_alert", AsyncMock()), \
         patch("backend.api.algo.order_inflight.position_busy",
               AsyncMock(return_value=None)), \
         patch("backend.api.algo.order_hold_gate.record_held_order", rec), \
         patch.object(agent_engine, "_v2_send_rich_alert", AsyncMock(return_value=False)), \
         patch.object(agent_engine, "dispatch", AsyncMock()), \
         patch("backend.api.algo.events.log_event", AsyncMock()):
        await agent_engine._cycle_dispatch_survivors(pending, _NOW, ctx, None)
    agent_engine._V2_LATCH.clear()
    assert sorted(c.kwargs["symbol"] for c in rec.await_args_list) == sorted(symbols)
    assert all(c.kwargs["auto_release_at"] is None for c in rec.await_args_list)


# ── Legs expiring today are never staged ─────────────────────────────

def _pos(**kw):
    base = dict(tradingsymbol=_SYM, quantity=-50, average_price=100.0, last_price=20.0)
    base.update(kw)
    return base


def test_metric_skips_a_leg_expiring_today():
    from backend.api.algo.grammar_tokens.metric_short_option_gain_from_entry_pct import (
        _metric_short_option_gain_from_entry_pct as metric)
    ctx = SimpleNamespace(now=_NOW)
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
               return_value=_NOW.date()):
        assert metric(ctx, _pos()) is None
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
               return_value=_NOW.date() + timedelta(days=3)):
        assert metric(ctx, _pos()) == 80.0


def test_unknown_expiry_on_a_live_tick_gives_no_match_until_it_is_known():
    from backend.api.algo.grammar_tokens.metric_short_option_gain_from_entry_pct import (
        _metric_short_option_gain_from_entry_pct as metric)
    live = SimpleNamespace(now=datetime.now(timezone.utc))
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol", return_value=None):
        assert metric(live, _pos()) is None
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
               return_value=date(2099, 1, 1)):
        assert metric(live, _pos()) == 80.0


@pytest.mark.asyncio
async def test_auto_release_stays_held_when_expiry_is_unknown():
    assert "expir" in await _refusal(20.0, expiry=None)


# ── Auto release re-check and order book ─────────────────────────────

def _held(**kw):
    base = dict(id=11, account="A1", symbol=_SYM, exchange="NFO", transaction_type="BUY",
                quantity=50, product="NRML", agent_id=7,
                hold_json=json.dumps({"category": "agent_close"}))
    base.update(kw)
    return SimpleNamespace(**base)


def _positions(qty=-50, avg=100.0):
    return [pd.DataFrame([{"tradingsymbol": _SYM, "exchange": "NFO", "product": "NRML",
                           "quantity": qty, "average_price": avg}])]


async def _refusal(ltp, *, positions=None, expiry=date(2099, 1, 1), row=None):
    from backend.api.algo import profit_hold
    quote = {f"NFO:{_SYM}": {"last_price": ltp}}
    with patch.object(profit_hold, "_read_positions",
                      AsyncMock(return_value=positions or _positions())), \
         patch.object(profit_hold, "_read_quote", AsyncMock(return_value=quote)), \
         patch("backend.api.algo.grammar._real_expiry_date_for_symbol", return_value=expiry):
        return await profit_hold.auto_release_refusal(row or _held(), _agent())


@pytest.mark.asyncio
async def test_auto_release_rechecks_the_target():
    assert await _refusal(20.0) is None                       # 80%
    assert "75" in await _refusal(40.0)                       # 60%
    assert await _refusal(0)                                  # no price: stay HELD


@pytest.mark.asyncio
async def test_auto_release_refuses_a_leg_expiring_today():
    from backend.shared.helpers.date_time_utils import timestamp_indian
    assert "expires today" in await _refusal(20.0, expiry=timestamp_indian().date())


@pytest.mark.asyncio
async def test_flat_position_is_left_to_the_release_position_check():
    assert await _refusal(40.0, positions=_positions(qty=0)) is None


@pytest.mark.asyncio
async def test_stale_positions_keep_the_row_held():
    stale = _positions()
    stale[0].attrs["stale"] = True
    assert await _refusal(20.0, positions=stale)


async def _book(book=None, error=None, row=None, rec=None):
    from backend.api.algo import profit_hold
    broker = MagicMock()
    broker.orders = MagicMock(return_value=book, side_effect=error)
    with patch("backend.brokers.get_broker", return_value=broker):
        out = await profit_hold.release_block(
            row or _held(), rec or {"category": "agent_close"})
    return out, broker


def _order(status, side="BUY", symbol=_SYM):
    return {"tradingsymbol": symbol, "transaction_type": side, "status": status}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["OPEN", "TRIGGER PENDING", "AMO REQ RECEIVED"])
@pytest.mark.parametrize("side", ["BUY", "SELL"])
async def test_resting_order_blocks_release(status, side):
    out, _ = await _book([_order(status, side)])
    assert out and "resting" in out


@pytest.mark.asyncio
async def test_finished_and_other_symbol_orders_do_not_block():
    out, _ = await _book([_order("COMPLETE"), _order("CANCELLED"),
                          _order("OPEN", symbol="OTHER")])
    assert out is None


@pytest.mark.asyncio
@pytest.mark.parametrize("book,error", [(None, None), (None, RuntimeError("down"))])
async def test_unreadable_book_blocks_release(book, error):
    out, _ = await _book(book, error)
    assert out and "not readable" in out


@pytest.mark.asyncio
async def test_expiry_close_release_never_reads_the_book():
    out, broker = await _book([_order("OPEN")], rec={"category": "expiry_close"})
    assert out is None
    broker.orders.assert_not_called()


@pytest.mark.asyncio
async def test_release_held_order_stays_held_on_a_resting_order():
    from backend.api.algo import order_release
    row = _held(status="HELD", detail="")
    session = MagicMock()
    session.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: row))
    session.commit = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    broker = MagicMock()
    broker.orders = MagicMock(return_value=[_order("OPEN")])
    with patch("backend.api.database.async_session", return_value=session), \
         patch("backend.brokers.get_broker", return_value=broker), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch.object(order_release, "closed_exchange_reason", AsyncMock(return_value=None)), \
         patch.object(order_release, "_release_verify_position", AsyncMock(return_value=None)), \
         patch.object(order_release, "_release_verify_price", AsyncMock()) as price:
        out = await order_release.release_held_order(11, "auto-release")
    assert out["ok"] is False and out["status"] == "HELD" and "resting" in out["reason"]
    assert row.status == "HELD"
    price.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_sweep_does_not_release_below_target():
    from backend.api.background_tasks import order_tasks
    row = _held(hold_json=json.dumps({"category": "agent_close",
                                      "auto_release_at": _NOW.isoformat()}))
    agent = _agent()
    results = [SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [row])),
               SimpleNamespace(scalar_one_or_none=lambda: agent)]
    session = MagicMock()
    session.execute = AsyncMock(side_effect=results)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    handler = AsyncMock()
    with patch("backend.api.database.async_session", return_value=session), \
         patch("backend.api.algo.order_release.get_release_handler", return_value=handler), \
         patch("backend.api.algo.profit_hold.auto_release_refusal",
               AsyncMock(return_value="below the 75% target")), \
         patch("backend.api.algo.order_events.write_event", AsyncMock()):
        released = await order_tasks._agent_close_auto_release_sweep_once(
            now=_NOW + timedelta(minutes=1))
    assert released == 0
    handler.assert_not_awaited()
