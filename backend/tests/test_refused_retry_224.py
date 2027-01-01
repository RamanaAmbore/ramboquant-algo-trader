"""#224: one rule for a refusal. Nothing else ran: give the fire back and retry
the whole chain. Something ran: the fire is consumed and the operator is told.

Every case goes through the engine's own dispatch or preamble runner. No broker.
"""
from __future__ import annotations

import asyncio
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

@pytest.fixture(autouse=True)
def _agent_owns_every_order():
    """#224 ownership is covered in test_takeover_and_replace_224_227."""
    class _All(set):
        def __contains__(self, item):
            return True
    with patch("backend.api.algo.order_replace.require_owner", AsyncMock()), \
         patch("backend.api.algo.actions_live.own_order_ids", AsyncMock(return_value=_All())):
        yield

pytestmark = pytest.mark.asyncio

OTHER = "NIFTY27JAN24000PE"
NEW = "NIFTY27JAN25000CE"


def _close(symbol=SYM):
    return {"type": "close_position",
            "params": {"account": ACCT, "symbol": symbol, "exchange": "NFO"}}


_PLACE = {"type": "place_order", "params": {
    "account": ACCT, "symbol": NEW, "exchange": "NFO", "quantity": 50, "side": "SELL"}}
_CANCEL = {"type": "cancel_all_orders",
           "params": {"scope": "account", "account": ACCT, "symbol": "BANKNIFTY27JANFUT"}}


class Engine:
    """One agent fired again and again through the real dispatch."""

    def __init__(self, actions, *, resolve=None, cancel=None, context=None):
        from backend.api.algo import actions as am, actions_live as al
        self.agent = SimpleNamespace(
            id=2, slug="loss-b", name="loss-b", kind="cycle", status="active",
            last_triggered_at=None, trigger_count=0, condition_first_true_at=None,
            preamble_fired_at=None, actions=actions, events=[], trade_mode="live")
        self.match = {"metric": "pnl", "scope": "positions.total", "account": ACCT,
                      "value": -5, "row": {}}
        self.key = agent_engine._latch_key(self.agent.slug, self.match)
        self.context = context or {}
        self.chase, self.alert = _chase_ok(), AsyncMock(return_value=True)
        self.cancel = cancel or AsyncMock(return_value=(1, 0))
        self.log, self.urgent, self.claimed = AsyncMock(), MagicMock(), False
        self.flush = AsyncMock()
        self.session = AsyncMock()
        self.session.__aenter__.return_value = self.session
        self.patches = _broker_side(self.chase)
        if resolve:
            self.patches.append(patch.object(al, "_al_close_resolve_position", resolve))
        if cancel is not False:
            self.patches.append(patch.object(al, "cancel_all_orders_scoped", self.cancel))

        async def claim(agent, **_kw):
            fresh, self.claimed = not self.claimed, True
            return fresh

        async def release(agent):
            self.claimed = False

        self.patches += [
            patch.object(am, "_resolve_mode", return_value="live"),
            patch.object(am, "_exchange_gate_passes", return_value=(True, "")),
            patch.object(am, "_log_action_success", AsyncMock()),
            patch("backend.shared.helpers.utils.is_prod_branch", return_value=False),
            patch("backend.shared.helpers.alert_utils.send_order_failure_alert", MagicMock()),
            patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER", self.urgent),
            patch.object(agent_engine, "async_session", return_value=self.session),
            patch.object(agent_engine_refusal, "async_session", return_value=self.session),
            patch.object(agent_engine_refusal, "release_preamble_claim", release),
            patch.object(agent_engine, "_cycle_claim_preamble_activation", claim),
            patch.object(agent_engine, "_v2_send_rich_alert", self.alert),
            patch.object(agent_engine, "dispatch", AsyncMock()),
            patch.object(agent_engine, "_resolve_agent_mode_bare",
                         AsyncMock(return_value="live")),
            patch("backend.api.algo.events.log_event", self.log),
            patch("backend.api.algo.events.agent_event_queue.flush", self.flush, create=True),
        ]

    def __enter__(self):
        agent_engine_refusal.REFUSED_KEYS.clear()
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()
        agent_engine._V2_LATCH.pop(self.key, None)
        agent_engine_refusal.REFUSED_KEYS.clear()

    async def fire(self, times=1, matches=None):
        for _ in range(times):
            ms = matches or [self.match]
            for m in ms:
                agent_engine._V2_LATCH[agent_engine._latch_key(self.agent.slug, m)] = {
                    "ts": datetime.now(timezone.utc), "val": -5}
            entry = {"agent": self.agent, "matches": ms, "latched_matches": ms,
                     "fire_matches": ms, "result": MagicMock(), "sim_mode": False,
                     "new_status": "cooldown", "bypass_schedule": False}
            await agent_engine._ae_dispatch_survivor_entry(
                entry, datetime.now(timezone.utc), dict(self.context), None)

    async def preamble(self):
        await agent_engine._cycle_run_preamble(
            self.agent, dict(self.context), datetime.now(timezone.utc),
            sim_mode=False, alert_state={})

    # what happened
    @property
    def chased(self):
        return [c.kwargs["symbol"] for c in self.chase.await_args_list]

    @property
    def not_retried(self):
        return [c for c in self.urgent.warning.call_args_list
                if "not retried, act manually" in c.args[0]]

    @property
    def latched(self):
        return self.key in agent_engine._V2_LATCH

    @property
    def events(self):
        return [c.args[1] for c in self.log.await_args_list if "latch" in c.args[1]]


async def _end(db, row_or_symbol, status="CANCELLED"):
    async with db() as s:
        for r in (await s.execute(AlgoOrder.__table__.select())).all():
            if r.id == getattr(row_or_symbol, "id", None) or r.symbol == row_or_symbol:
                o = await s.get(AlgoOrder, r.id)
                o.status, o.filled_at = status, datetime.now(timezone.utc)
        await s.commit()


# ── nothing else ran: the whole chain retries cleanly ──────────────────────

async def test_single_action_gives_the_fire_back_then_acts_once(db, quiet):
    holder = await _row(db)
    with Engine([_close()]) as e:
        await e.fire()
        assert not e.latched and e.chased == [] and not e.not_retried
        restored = e.session.execute.await_args.args[0].compile().params
        assert restored["status"] == "active" and restored["last_triggered_at"] is None
        await e.fire(2)
        assert e.alert.await_count == 1  # the breach is announced once
        await _end(db, holder)
        await e.fire()
        assert e.chased == [SYM] and e.latched


async def test_p3_the_retry_is_on_record_before_it_acts(db, quiet):
    holder = await _row(db)
    with Engine([_close(), _PLACE]) as e:
        await e.fire()
        assert e.chased == [] and not e.latched and not e.not_retried
        await _end(db, holder)
        order = MagicMock()
        order.attach_mock(e.log, "log")
        order.attach_mock(e.flush, "flush")
        order.attach_mock(e.chase, "chase")
        await e.fire()
        assert e.chased == [SYM, NEW]
        calls = [c.args[1] if c[0] == "log" else c[0] for c in order.mock_calls
                 if c[0] in ("log", "flush", "chase")]
        taken = calls.index("latch_taken")
        assert calls[taken + 1] == "flush" and taken < calls.index("chase")
        # a restart lands on the latch the retry took
        now = datetime.now(timezone.utc)
        agent_engine._V2_LATCH.pop(e.key, None)
        agent_engine._hydrate_latch_from_rows(
            [(e.agent.slug, json.loads(json.dumps(c.args[3])), now)
             for c in e.log.await_args_list if "latch" in c.args[1]],
            today=session_date_of(now))
        assert e.latched and not agent_engine_refusal.REFUSED_KEYS


async def test_restart_while_refused_still_retries_without_a_second_alert(db, quiet):
    holder = await _row(db)
    with Engine([_close()]) as e:
        await e.fire()
        detail = json.loads(json.dumps(e.log.await_args_list[-1].args[3]))
        agent_engine_refusal.REFUSED_KEYS.clear()
        now = datetime.now(timezone.utc)
        agent_engine._hydrate_latch_from_rows(
            [(e.agent.slug, detail, now)], today=session_date_of(now))
        assert not e.latched and e.key in agent_engine_refusal.REFUSED_KEYS
        await _end(db, holder)
        await e.fire()
        assert e.chased == [SYM] and e.alert.await_count == 1


@pytest.mark.parametrize("skip", ["gate", "halt"])
async def test_p4_a_skipped_retry_does_not_lose_the_fire(db, quiet, skip):
    from backend.api.algo import actions as am
    holder = await _row(db)
    with Engine([_close()]) as e:
        await e.fire()
        await _end(db, holder)
        blocked = (patch.object(am, "_exchange_gate_passes", return_value=(False, "closed"))
                   if skip == "gate" else patch.object(am, "_resolve_mode", return_value="halt"))
        with blocked, patch.object(am, "_al_dispatch_halt_action", AsyncMock()):
            await e.fire()
        assert e.chased == [] and not e.latched and e.events[-1] == "latch_released"
        await e.fire()
        assert e.chased == [SYM] and e.latched and e.alert.await_count == 1


async def test_p5a_preamble_survives_a_closed_market_retry(db, quiet):
    from backend.api.algo import actions as am
    holder = await _row(db)
    with Engine([]) as e:
        e.agent.preamble = [_close()]
        await e.preamble()
        assert not e.claimed
        await _end(db, holder)
        with patch.object(am, "_exchange_gate_passes", return_value=(False, "closed")):
            await e.preamble()
        assert not e.claimed and e.chased == []
        await e.preamble()
        await e.preamble()
        assert e.chased == [SYM] and e.claimed


async def test_p5b_preamble_claim_is_given_back_in_the_database(db, quiet):
    holder = await _row(db)
    with Engine([]) as e:
        e.agent.preamble = [_close()]
        await e.preamble()
        assert not e.claimed
        agent_engine_refusal.REFUSED_KEYS.clear()  # restart: nothing in memory
        await _end(db, holder)
        await e.preamble()
        assert e.chased == [SYM]


async def test_preamble_order_after_a_refused_close_waits_with_it(db, quiet):
    holder = await _row(db)
    with Engine([]) as e:
        e.agent.preamble = [_close(), _PLACE]
        await e.preamble()
        assert e.chased == [] and not e.claimed and not e.not_retried
        await _end(db, holder)
        await e.preamble()
        assert e.chased == [SYM, NEW]


# ── something ran: consumed, and the operator is told ──────────────────────

async def _assert_consumed(e, holder_id):
    assert e.latched and "latch_released" not in e.events
    e.session.execute.assert_awaited_once()  # the fire's own status write only
    [alert] = e.not_retried
    assert f"order #{holder_id}" in alert.args[0] and ACCT not in alert.args[0]
    assert alert.kwargs["extra"]["action_required"]


async def test_p1_order_then_refused_close_is_consumed(db, quiet):
    holder = await _row(db)
    with Engine([_PLACE, _close()]) as e:
        await e.fire()
        assert e.chased == [NEW]
        await _assert_consumed(e, holder.id)
        assert "close_position" in e.not_retried[0].args[0]


async def test_p2_a_second_account_does_not_find_the_fire_given_back(db, quiet):
    await _row(db)
    with Engine([_PLACE, _close()]) as e:
        await e.fire()
        assert not agent_engine_refusal.REFUSED_KEYS
        assert not agent_engine_refusal.is_refused_retry(
            e.agent, {"latched_matches": [e.match]})


async def test_p6_a_fire_never_refused_is_untouched(db, quiet):
    with Engine([_close()]) as e:
        await e.fire()
        assert e.chased == [SYM] and e.latched and e.events == [] and not e.not_retried


async def test_d1_a_cancel_ran_so_nothing_is_repeated(db, quiet):
    holder = await _row(db)
    with Engine([_CANCEL, _close()]) as e:
        await e.fire()
        assert e.cancel.await_count == 1
        await _assert_consumed(e, holder.id)


async def test_d2_one_close_failed_one_held_is_consumed(db, quiet):
    holder = await _row(db, symbol=OTHER)
    resolve = AsyncMock(side_effect=lambda a, symbol, *r:
                        None if symbol == SYM else ("BUY", 50, "NRML"))
    with Engine([_close(), _close(OTHER)], resolve=resolve) as e:
        await e.fire()
        assert [r.status for r in await _rows(db)].count("REJECTED") == 1
        await _assert_consumed(e, holder.id)


async def test_partial_sweep_is_consumed(db, quiet):
    import pandas as pd
    holder = await _row(db, symbol=OTHER)
    frame = pd.DataFrame([dict(account=ACCT, tradingsymbol=s, exchange="NFO", quantity=-50,
                               product="NRML", last_price=10.0) for s in (SYM, OTHER)])
    with Engine([{"type": "chase_close_positions", "params": {}}],
                context={"df_positions": frame}) as e:
        await e.fire()
        assert e.chased == [SYM]
        await _assert_consumed(e, holder.id)


# ── a cancel earlier in the chain ──────────────────────────────────────────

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
    (None, "HANGS", 0, 0),         # the book does not answer in time
])
async def test_cancel_earlier_in_the_chain(db, quiet, error, status, filled, closes):
    from backend.api.algo import actions_live
    from backend.api.routes import orders_helpers, orders_partial_fill
    truth = orders_helpers.OrderTruth(available=True, algo_status=status, filled_quantity=filled)

    async def book():
        if status == "HANGS":
            await asyncio.sleep(30)
        return {}

    await _row(db, broker_order_id="B1")
    cancel = {"type": "cancel_all_orders", "params": {"scope": "account", "account": ACCT}}
    with patch("backend.brokers.registry.all_brokers", return_value=[_broker(error)]), \
         patch.object(actions_live, "_CANCEL_CONFIRM_TIMEOUT_S", 0.05), \
         patch.object(orders_partial_fill, "_fresh_book", book), \
         patch.object(orders_helpers, "get_broker_order_truth", AsyncMock(return_value=truth)), \
         patch("backend.api.algo.order_poll.reconcile_row_and_followup", AsyncMock()), \
         patch.object(orders_partial_fill, "settle_ended_orders", AsyncMock()), \
         Engine([cancel, _close()], cancel=False) as e:
        await asyncio.wait_for(e.fire(), 5)
        assert e.chase.await_count == closes


# ── edges ──────────────────────────────────────────────────────────────────

def _frame(*symbols):
    import pandas as pd
    return pd.DataFrame([dict(account=ACCT, tradingsymbol=s, exchange="NFO", quantity=-50,
                              product="NRML", last_price=10.0) for s in symbols])


async def test_sweep_with_a_failed_and_a_held_position_is_consumed(db, quiet):
    from backend.api.algo import actions_live as al
    holder = await _row(db, symbol=OTHER)
    preflight = AsyncMock(side_effect=lambda a, o: (
        {"ok": False, "blocked": [{"code": "X", "reason": "no"}]}
        if o["tradingsymbol"] == SYM else {"ok": True}))
    with Engine([{"type": "chase_close_positions", "params": {}}],
                context={"df_positions": _frame(SYM, OTHER)}) as e, \
         patch.object(al, "run_preflight", preflight):
        await e.fire()
        assert [r.status for r in await _rows(db)].count("REJECTED") == 1
        await _assert_consumed(e, holder.id)


async def test_a_failing_claim_release_never_escapes_the_preamble(db, quiet):
    await _row(db)
    with Engine([]) as e, \
         patch.object(agent_engine_refusal, "release_preamble_claim",
                      AsyncMock(side_effect=RuntimeError("db down"))):
        e.agent.preamble = [_close()]
        await e.preamble()


async def test_release_preamble_claim_writes_the_database():
    session = AsyncMock()
    session.__aenter__.return_value = session
    agent = SimpleNamespace(id=7, preamble_fired_at=datetime.now(timezone.utc))
    with patch.object(agent_engine_refusal, "async_session", return_value=session):
        await agent_engine_refusal.release_preamble_claim(agent)
    stmt = session.execute.await_args.args[0].compile()
    assert stmt.params["preamble_fired_at"] is None and stmt.params["id_1"] == 7
    session.commit.assert_awaited_once()
    assert agent.preamble_fired_at is None


async def test_a_new_match_joining_a_skipped_retry_does_not_consume_it(db, quiet):
    from backend.api.algo import actions as am
    holder = await _row(db)
    with Engine([_close()]) as e:
        await e.fire()
        await _end(db, holder)
        both = [e.match, {**e.match, "account": "TEST002"}]
        with patch.object(am, "_exchange_gate_passes", return_value=(False, "closed")):
            await e.fire(matches=both)
        assert not e.latched and e.events[-1] == "latch_released"
        assert e.alert.await_count == 2  # the new breach is announced
        await e.fire()
        assert e.chased == [SYM]


async def test_preamble_marker_survives_the_session_reset(db, quiet):
    from backend.api.algo import actions as am
    holder = await _row(db)
    with Engine([]) as e:
        e.agent.preamble = [_close()]
        await e.preamble()
        saved = agent_engine._V2_LAST_RESET_DATE
        agent_engine._V2_LAST_RESET_DATE = None
        agent_engine._maybe_reset_v2_state(datetime.now().date(), live=True)
        agent_engine._V2_LAST_RESET_DATE = saved
        await _end(db, holder)
        with patch.object(am, "_exchange_gate_passes", return_value=(False, "closed")):
            await e.preamble()
        await e.preamble()
        assert e.chased == [SYM]


async def test_preamble_order_never_runs_after_our_own_pending_close(db, quiet):
    await _row(db, agent_id=2)
    with Engine([]) as e:
        e.agent.preamble = [_close(), _PLACE]
        await e.preamble()
        assert e.chased == []
