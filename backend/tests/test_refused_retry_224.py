"""#224: a retry after a refusal runs only what was refused.

Every case goes through the engine's own `_ae_dispatch_survivor_entry`. No broker.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import agent_engine, agent_engine_refusal
from backend.api.models import AlgoOrder
from backend.shared.helpers.session_anchor import session_date_of
from backend.tests.test_position_busy_224 import (  # noqa: F401  (fixtures)
    ACCT, SYM, _broker_side, _chase_ok, _row, _rows, db, quiet,
)

pytestmark = pytest.mark.asyncio

OTHER = "NIFTY27JAN24000PE"


def _close(symbol=SYM):
    return {"type": "close_position",
            "params": {"account": ACCT, "symbol": symbol, "exchange": "NFO"}}


_CANCEL = {"type": "cancel_all_orders",
           "params": {"scope": "account", "account": ACCT, "symbol": "BANKNIFTY27JANFUT"}}


class Engine:
    """One agent fired again and again through the real dispatch."""

    def __init__(self, actions, *, resolve=None, preflight=None, cancel=None, context=None):
        from backend.api.algo import actions as am, actions_live as al
        self.agent = SimpleNamespace(
            id=2, slug="loss-b", name="loss-b", kind="cycle", status="active",
            last_triggered_at=None, trigger_count=0, condition_first_true_at=None,
            actions=actions, events=[], trade_mode="live")
        self.match = {"metric": "pnl", "scope": "positions.total", "account": ACCT,
                      "value": -5, "row": {}}
        self.key = agent_engine._latch_key(self.agent.slug, self.match)
        self.context = context or {}
        self.chase, self.alert = _chase_ok(), AsyncMock(return_value=True)
        self.cancel = cancel or AsyncMock(return_value=(1, 0))
        self.log = AsyncMock()
        session = AsyncMock()
        session.__aenter__.return_value = session
        self.patches = _broker_side(self.chase)
        if resolve:
            self.patches.append(patch.object(al, "_al_close_resolve_position", resolve))
        if preflight:
            self.patches.append(patch.object(al, "run_preflight", preflight))
        if cancel is not False:
            self.patches.append(patch.object(al, "cancel_all_orders_scoped", self.cancel))
        self.patches += [
            patch.object(am, "_resolve_mode", return_value="live"),
            patch.object(am, "_exchange_gate_passes", return_value=(True, "")),
            patch.object(am, "_log_action_success", AsyncMock()),
            patch("backend.shared.helpers.utils.is_prod_branch", return_value=False),
            patch("backend.shared.helpers.alert_utils.send_order_failure_alert", MagicMock()),
            patch.object(agent_engine, "async_session", return_value=session),
            patch.object(agent_engine_refusal, "async_session", return_value=session),
            patch.object(agent_engine, "_v2_send_rich_alert", self.alert),
            patch.object(agent_engine, "dispatch", AsyncMock()),
            patch.object(agent_engine, "_resolve_agent_mode_bare",
                         AsyncMock(return_value="live")),
            patch("backend.api.algo.events.log_event", self.log),
        ]

    def __enter__(self):
        agent_engine_refusal.PLANS.clear()
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()
        agent_engine._V2_LATCH.pop(self.key, None)
        agent_engine_refusal.PLANS.clear()

    async def fire(self, times=1):
        for _ in range(times):
            agent_engine._V2_LATCH[self.key] = {"ts": datetime.now(timezone.utc), "val": -5}
            entry = {"agent": self.agent, "matches": [self.match],
                     "latched_matches": [self.match], "fire_matches": [self.match],
                     "result": MagicMock(), "sim_mode": False,
                     "new_status": "cooldown", "bypass_schedule": False}
            await agent_engine._ae_dispatch_survivor_entry(
                entry, datetime.now(timezone.utc), dict(self.context), None)


async def _free(db, row):
    async with db() as s:
        (await s.get(AlgoOrder, row.id)).status = "CANCELLED"
        await s.commit()


def _chased(engine):
    return [c.kwargs["symbol"] for c in engine.chase.await_args_list]


async def test_retry_never_repeats_a_cancel(db, quiet):
    holder = await _row(db)
    with Engine([_CANCEL, _close()]) as e:
        await e.fire(3)
        assert e.cancel.await_count == 1 and e.chase.await_count == 0
        await _free(db, holder)
        await e.fire()
        assert e.cancel.await_count == 1 and _chased(e) == [SYM]


async def test_retry_never_repeats_a_failed_close(db, quiet):
    holder = await _row(db, symbol=OTHER)
    resolve = AsyncMock(side_effect=lambda a, symbol, *r:
                        None if symbol == SYM else ("BUY", 50, "NRML"))
    with Engine([_close(), _close(OTHER)], resolve=resolve) as e:
        await e.fire(3)
        assert [r.status for r in await _rows(db)].count("REJECTED") == 1
        await _free(db, holder)
        await e.fire()
        assert _chased(e) == [OTHER]
        assert [r.status for r in await _rows(db)].count("REJECTED") == 1


async def test_retry_never_repeats_a_completed_close(db, quiet):
    holder = await _row(db, symbol=OTHER)
    with Engine([_close(), _close(OTHER)]) as e:
        await e.fire(3)
        assert _chased(e) == [SYM]
        async with db() as s:  # our own close ended long ago
            for r in (await s.execute(AlgoOrder.__table__.select())).all():
                if r.symbol == SYM:
                    (await s.get(AlgoOrder, r.id)).status = "CANCELLED"
            await s.commit()
        await _free(db, holder)
        await e.fire()
        assert _chased(e) == [SYM, OTHER]


def _position(symbol):
    return dict(account=ACCT, tradingsymbol=symbol, exchange="NFO", quantity=-50,
                product="NRML", last_price=10.0)


async def test_sweep_retry_skips_the_position_that_already_failed(db, quiet):
    import pandas as pd
    holder = await _row(db, symbol=OTHER)
    preflight = AsyncMock(side_effect=lambda a, o: (
        {"ok": False, "blocked": [{"code": "X", "reason": "no"}]}
        if o["tradingsymbol"] == SYM else {"ok": True}))
    context = {"df_positions": pd.DataFrame([_position(SYM), _position(OTHER)])}
    with Engine([{"type": "chase_close_positions", "params": {}}],
                preflight=preflight, context=context) as e:
        await e.fire(3)
        assert [r.status for r in await _rows(db)].count("REJECTED") == 1
        await _free(db, holder)
        await e.fire()
        assert _chased(e) == [OTHER]
        assert [r.status for r in await _rows(db)].count("REJECTED") == 1


async def test_the_leg_skipped_after_a_refusal_runs_once_with_it(db, quiet):
    holder = await _row(db)
    place = {"type": "place_order", "params": {
        "account": ACCT, "symbol": "NIFTY27JAN25000CE", "exchange": "NFO",
        "quantity": 50, "side": "SELL"}}
    with Engine([_CANCEL, _close(), place]) as e:
        await e.fire(2)
        assert e.chase.await_count == 0
        await _free(db, holder)
        await e.fire()
        assert _chased(e) == [SYM, "NIFTY27JAN25000CE"] and e.cancel.await_count == 1


async def test_holder_closed_the_position_meanwhile(db, quiet):
    from backend.api.routes import orders_place
    holder = await _row(db)
    resolve = AsyncMock(return_value=("BUY", 50, "NRML"))
    with Engine([_close()], resolve=resolve) as e:
        await e.fire()
        await _free(db, holder)
        resolve.return_value = None
        with patch.object(orders_place, "_fetch_net_position_qty", AsyncMock(return_value=0.0)):
            await e.fire()
        assert [r.status for r in await _rows(db)] == ["CANCELLED"]
        assert not agent_engine_refusal.PLANS


async def test_restart_keeps_what_was_refused(db, quiet):
    holder = await _row(db)
    with Engine([_CANCEL, _close()]) as e:
        await e.fire()
        released = [c for c in e.log.await_args_list if c.args[1] == "latch_released"]
        detail = json.loads(json.dumps(released[-1].args[3]))
        agent_engine_refusal.PLANS.clear()  # restart
        now = datetime.now(timezone.utc)
        agent_engine._hydrate_latch_from_rows(
            [(e.agent.slug, detail, now)], today=session_date_of(now))
        await _free(db, holder)
        await e.fire()
        assert e.cancel.await_count == 1 and _chased(e) == [SYM]


def _broker(cancel_error=None):
    broker = MagicMock(account=ACCT)
    broker.orders.return_value = [
        {"order_id": "B1", "status": "OPEN", "tradingsymbol": SYM, "variety": "regular"}]
    broker.cancel_order.side_effect = cancel_error
    return broker


@pytest.mark.parametrize("error,status,filled,closes", [
    (None, "CANCELLED", 0, 1),
    (RuntimeError("rejected"), "CANCELLED", 0, 0),
    (None, "FILLED", 50, 0),       # accepted, but it had filled
    (None, "CANCELLED", 25, 0),    # part filled
    (None, None, 0, 0),            # still resting
])
async def test_cancel_earlier_in_the_chain_frees_the_close(db, quiet, error, status, filled, closes):
    from backend.api.routes import orders_helpers, orders_partial_fill
    truth = orders_helpers.OrderTruth(available=True, algo_status=status, filled_quantity=filled)
    await _row(db, broker_order_id="B1")
    cancel = {"type": "cancel_all_orders",
              "params": {"scope": "account", "account": ACCT}}
    with patch("backend.brokers.registry.all_brokers", return_value=[_broker(error)]), \
         patch.object(orders_partial_fill, "_fresh_book", AsyncMock(return_value={})), \
         patch.object(orders_helpers, "get_broker_order_truth", AsyncMock(return_value=truth)), \
         patch("backend.api.algo.order_poll.reconcile_row_and_followup", AsyncMock()), \
         patch.object(orders_partial_fill, "settle_ended_orders", AsyncMock()), \
         Engine([cancel, _close()], cancel=False) as e:
        await e.fire()
        assert e.chase.await_count == closes


async def test_preamble_retries_only_the_refused_entry(db, quiet):
    holder = await _row(db)
    with Engine([]) as e:
        e.agent.preamble = [_CANCEL, _close()]
        claim = AsyncMock(side_effect=[True, False, False])

        async def run():
            await agent_engine._cycle_run_preamble(
                e.agent, {}, datetime.now(timezone.utc), sim_mode=False, alert_state={})

        with patch.object(agent_engine, "_cycle_claim_preamble_activation", claim):
            await run()
            await run()
            await _free(db, holder)
            await run()
        assert e.cancel.await_count == 1 and _chased(e) == [SYM]


async def test_fan_out_retries_only_the_refused_row(db, quiet):
    from backend.api.algo import actions as am
    holder = await _row(db, symbol=OTHER)

    def bind(params, context):
        return {**params, "symbol": context["_matched_row"]["tradingsymbol"]}, None

    rows = [{"metric": "pnl", "scope": "positions.any", "account": ACCT, "value": -5,
             "row": {"tradingsymbol": s}} for s in (SYM, OTHER)]
    with Engine([_CANCEL, _close()]) as e, \
         patch.object(am, "resolve_row_ref_params", bind), \
         patch.object(agent_engine, "_ae_actions_use_row_ref", return_value=True):

        async def fire(matches):
            entry = {"agent": e.agent, "matches": matches, "latched_matches": matches,
                     "fire_matches": matches, "result": MagicMock(), "sim_mode": False,
                     "new_status": "cooldown", "bypass_schedule": False}
            await agent_engine._ae_dispatch_survivor_entry(
                entry, datetime.now(timezone.utc), {}, None)

        await fire(rows)
        cancels = e.cancel.await_count
        await _free(db, holder)
        await fire(rows[1:])
        assert _chased(e)[-1] == OTHER and e.cancel.await_count == cancels
        assert not agent_engine_refusal.PLANS


_HEDGED = {"type": "place_order", "params": {
    "account": ACCT, "symbol": "NIFTY27JAN25000CE", "exchange": "NFO",
    "quantity": 50, "side": "SELL", "hedge_pct": 100}}


async def test_a_refused_parent_later_gets_its_hedge_too(db, quiet):
    from backend.api.algo import actions_live as al
    holder = await _row(db, symbol="NIFTY27JAN25000CE")
    asked = []

    async def hedge(*args, **kwargs):
        from backend.api.algo.order_inflight import wanted
        asked.append(wanted(ACCT, OTHER, "NRML"))  # the hedge is another contract
        return None, None

    with patch.object(al, "_al_hedge_precheck_and_guard", AsyncMock(return_value={"x": 1})), \
         patch.object(al, "_al_resolve_and_prepare_hedge", hedge), \
         Engine([_HEDGED]) as e:
        await e.fire()
        assert agent_engine_refusal.PLANS[e.key]["run"] == {"0": None}
        await _free(db, holder)
        await e.fire()
        assert _chased(e) == ["NIFTY27JAN25000CE"] and asked == [True]


def test_what_a_refusal_owes():
    from backend.api.algo.order_inflight import Ledger
    held = [[ACCT, SYM, "NRML"]]
    owed = agent_engine_refusal.owed
    assert owed("close_position", Ledger(held=held)) == (True, held)
    assert owed("chase_close_positions", Ledger(held=held, placed=1)) == (True, held)
    assert owed("expiry_auto_close", Ledger(held=held, placed=1)) == (True, None)
    assert owed("place_order", Ledger(held=held)) == (True, None)
    assert owed("place_order", Ledger(held=held, placed=1))[0] is False


async def test_an_expiry_retry_is_not_narrowed(db, quiet):
    """A leg that turned ITM since the refusal must be staged by the retry."""
    from backend.api.algo.order_inflight import claim_or_refuse
    await _row(db)
    legs, staged = [SYM], []

    async def expiry(agent, context, params):
        for symbol in legs:
            if await claim_or_refuse(agent, "expiry_close", ACCT, "NFO", symbol,
                                     "NRML", "BUY", 50):
                staged.append(symbol)

    with Engine([{"type": "expiry_auto_close", "params": {}}]) as e, \
         patch("backend.api.algo.actions_live._action_live_expiry_auto_close", expiry):
        await e.fire()
        legs.append(OTHER)
        await e.fire()
        assert staged == [OTHER]


@pytest.mark.parametrize("why", ["own", "cancelled_by_operator"])
async def test_the_open_leg_never_runs_without_its_close(db, quiet, why):
    from backend.api.algo import actions_live as al
    # the first close is somebody else's, the second is not
    await _row(db, symbol=OTHER)
    mine = await _row(db, agent_id=2, status="HELD")
    place = {"type": "place_order", "params": {
        "account": ACCT, "symbol": "NIFTY27JAN25000CE", "exchange": "NFO",
        "quantity": 50, "side": "SELL"}}
    chain = [_close(OTHER), _close(), place]
    if why == "cancelled_by_operator":
        await _free(db, mine)
    with patch.object(al, "_al_agent_close_recently_cancelled_this_session",
                      AsyncMock(return_value=True)), Engine(chain) as e:
        e.agent.require_release = why != "own"
        await e.fire(3)
        assert "NIFTY27JAN25000CE" not in _chased(e)
        assert "2" not in agent_engine_refusal.PLANS[e.key]["run"]


async def test_preamble_sweep_retry_skips_the_failed_position(db, quiet):
    import pandas as pd
    holder = await _row(db, symbol=OTHER)
    preflight = AsyncMock(side_effect=lambda a, o: (
        {"ok": False, "blocked": [{"code": "X", "reason": "no"}]}
        if o["tradingsymbol"] == SYM else {"ok": True}))
    context = {"df_positions": pd.DataFrame([_position(SYM), _position(OTHER)])}
    claim = AsyncMock(side_effect=[True, False, False])
    with Engine([], preflight=preflight) as e, \
         patch.object(agent_engine, "_cycle_claim_preamble_activation", claim):
        e.agent.preamble = [{"type": "chase_close_positions", "params": {}}]

        async def run(**kw):
            await agent_engine._cycle_run_preamble(
                e.agent, dict(context), datetime.now(timezone.utc),
                alert_state={}, **{"sim_mode": False, **kw})

        await run()
        await run()
        await _free(db, holder)
        await run()
        assert [r.status for r in await _rows(db)].count("REJECTED") == 1
        assert _chased(e) == [OTHER]


async def test_a_sim_run_leaves_live_retry_state_alone(db, quiet):
    with Engine([_close()]) as e, \
         patch.object(agent_engine, "_cycle_claim_preamble_activation",
                      AsyncMock(return_value=False)):
        plans = {e.key: {"sig": "s", "run": {"0": None}}}
        agent_engine_refusal.PLANS.update(plans)
        agent_engine_refusal.PREAMBLE_PENDING[2] = ("sig", {0: None})
        e.agent.preamble = [_close()]
        await agent_engine._cycle_run_preamble(
            e.agent, {}, datetime.now(timezone.utc), sim_mode=True, alert_state={})
        assert agent_engine_refusal.PREAMBLE_PENDING.pop(2) == ("sig", {0: None})
        assert not agent_engine_refusal.is_live_entry({"sim_mode": True})
        assert agent_engine_refusal.PLANS == plans


async def test_a_later_full_fire_records_its_refusal_again(db, quiet):
    """A new breach writes `triggered`, which hydration reads as "not owed"."""
    await _row(db)
    with Engine([_close()]) as e:
        await e.fire()
        extra = {**e.match, "account": "TEST002"}
        entry = {"agent": e.agent, "matches": [e.match, extra],
                 "latched_matches": [e.match, extra], "fire_matches": [e.match, extra],
                 "result": MagicMock(), "sim_mode": False,
                 "new_status": "cooldown", "bypass_schedule": False}
        e.log.reset_mock()
        await agent_engine._ae_dispatch_survivor_entry(
            entry, datetime.now(timezone.utc), {}, None)
        released = [c for c in e.log.await_args_list if c.args[1] == "latch_released"]
        assert len(released) == 2
