"""#224 stage 1: one "is this contract already being worked" gate.

Drives the real query against sqlite, then the real action paths. No broker.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.algo import agent_engine, agent_engine_refusal, order_inflight
from backend.api.algo.order_inflight import (
    claim_or_refuse, ledger, position_busy, release_refusal,
)
from backend.api.models import AlgoOrder

pytestmark = pytest.mark.asyncio

ACCT, SYM = "TEST001", "NIFTY27JAN24000CE"


@pytest.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(AlgoOrder.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    order_inflight._EPISODES.clear()
    order_inflight._LOCKS.clear()
    with patch("backend.api.database.async_session", factory):
        yield factory
    await engine.dispose()


@pytest.fixture
def quiet():
    """Capture the skip log, audit and alert."""
    with patch.object(order_inflight, "_log_skip", AsyncMock()) as log, \
         patch.object(order_inflight, "_audit_skip", MagicMock()) as audit, \
         patch.object(order_inflight, "_alert_refused", AsyncMock()) as alert:
        yield SimpleNamespace(log=log, audit=audit, alert=alert)


def _agent(id=1, slug="loss-a"):
    return SimpleNamespace(id=id, slug=slug, name=slug, kind="cycle")


async def _row(factory, **over):
    values = dict(account=ACCT, symbol=SYM, exchange="NFO", transaction_type="BUY",
                  quantity=50, status="OPEN", mode="live", engine="live", product="NRML",
                  agent_id=99, source="ticket")
    values.update(over)
    async with factory() as s:
        row = AlgoOrder(**values)
        s.add(row)
        await s.commit()
        return row


async def _busy(symbol=SYM, product="NRML", account=ACCT, **kw):
    return await position_busy(account, "NFO", symbol, product, **kw)


# ── the key ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("status", ["HELD", "OPEN", "CANCEL_FAILED"])
async def test_unresolved_row_holds_the_contract(db, status):
    row = await _row(db, status=status)
    with patch.object(order_inflight, "_exp_verify_cancel_failed_leg",
                      AsyncMock(return_value=True)):
        assert (await _busy()).order_id == row.id


@pytest.mark.parametrize("over", [
    {"status": "FILLED"}, {"status": "CANCELLED"}, {"status": "REJECTED"},
    {"status": "UNFILLED"}, {"mode": "paper"}, {"mode": "sim"}, {"mode": "shadow"},
    {"mode": "draft"}, {"product": "MIS"}, {"symbol": "NIFTY27JAN24000PE"},
    {"symbol": "NIFTY27JAN24500CE"}, {"account": "TEST002"},
])
async def test_what_does_not_hold_the_contract(db, over):
    await _row(db, **over)
    assert await _busy() is None


async def test_opposite_side_holds_too(db):
    await _row(db, transaction_type="SELL")
    assert await _busy() is not None


async def test_unreadable_is_busy(db):
    with patch("backend.api.database.async_session", side_effect=RuntimeError("down")):
        assert (await _busy()).order_id is None


async def test_cancel_failed_confirmed_ended_frees_it(db):
    await _row(db, status="CANCEL_FAILED")
    with patch.object(order_inflight, "_exp_verify_cancel_failed_leg",
                      AsyncMock(return_value=False)):
        assert await _busy() is None


async def test_old_session_row_counts_only_while_chased(db):
    row = await _row(db, created_at=datetime.now(timezone.utc) - timedelta(days=5))
    assert await _busy() is None
    with patch("backend.api.algo.chase.is_chase_active", return_value=True):
        assert (await _busy()).order_id == row.id


# ── refusal: skip log, audit, one alert per episode ────────────────────────

async def _claim(agent, **kw):
    return await claim_or_refuse(agent, "close_position", ACCT, "NFO", SYM, "NRML",
                                 "BUY", 50, **kw)


async def test_refusal_alerts_once_per_episode_and_again_after_free(db, quiet):
    row = await _row(db)
    assert await _claim(_agent()) is False
    assert await _claim(_agent()) is False
    assert quiet.alert.await_count == 1 and quiet.audit.call_count == 1
    assert quiet.log.await_count == 2
    assert f"order #{row.id}" in quiet.alert.await_args.args[-1]
    async with db() as s:
        (await s.get(AlgoOrder, row.id)).status = "FILLED"
        await s.commit()
    assert await _claim(_agent()) is True
    await _row(db)
    assert await _claim(_agent()) is False
    assert quiet.alert.await_count == 2


async def test_agent_rescanning_its_own_order_is_quiet(db, quiet):
    await _row(db, agent_id=1, status="HELD")
    with ledger() as led:
        assert await _claim(_agent(id=1)) is False
    assert led.foreign == 0 and led.refused == 1
    quiet.alert.assert_not_awaited()
    quiet.audit.assert_not_called()


@pytest.mark.parametrize("slug,urgent", [("loss-positions", True), ("expiry-close-cycles", True),
                                         ("exit-tp", False)])
async def test_expiry_and_loss_alerts_are_urgent(slug, urgent):
    sender = MagicMock()
    log = MagicMock()
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER", log), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert", sender):
        await order_inflight._alert_refused(slug, 1, "close_position", ACCT, "NFO",
                                            SYM, "BUY", 50, "held by order #1")
    assert log.warning.called is urgent and sender.called is (not urgent)
    if urgent:
        extra = log.warning.call_args.kwargs["extra"]
        assert extra["action_required"] and ACCT not in extra["body"]


# ── release ────────────────────────────────────────────────────────────────

async def test_release_ignores_own_row_and_the_older_hold_goes_first(db, quiet):
    first = await _row(db, status="HELD")
    assert await release_refusal(first, "agent_close") is None
    second = await _row(db, status="HELD")
    assert await release_refusal(first, "agent_close") is None
    assert await release_refusal(second, "agent_close") is not None


async def test_release_refused_while_another_order_works(db, quiet):
    held = await _row(db, status="HELD")
    await _row(db, status="OPEN")
    assert await release_refusal(held, "expiry_close")
    assert quiet.alert.await_args.args[0] == "expiry-close"


# ── real action paths ──────────────────────────────────────────────────────

_CLOSE = {"account": ACCT, "symbol": SYM, "exchange": "NFO"}


def _broker_side(chase):
    """Everything around the gate that would reach a broker."""
    from backend.api.algo import actions_live as al
    return [
        patch.object(al, "_al_close_resolve_position", AsyncMock(return_value=("BUY", 50, "NRML"))),
        patch.object(al, "_al_close_fetch_broker_ltp", AsyncMock(return_value=(None, 10.0))),
        patch.object(al, "run_preflight", AsyncMock(return_value={"ok": True, "diagnostics": {}})),
        patch("backend.api.algo.chase.chase_order", chase),
        patch("backend.api.algo.order_events.write_event", AsyncMock()),
    ]


async def _run(agent, actions, chase):
    from backend.api.algo import actions as am
    success, skipped = AsyncMock(), AsyncMock()
    patches = _broker_side(chase) + [
        patch.object(am, "_resolve_mode", return_value="live"),
        patch.object(am, "_exchange_gate_passes", return_value=(True, "")),
        patch.object(am, "_log_action_success", success),
        patch.object(am, "_al_log_action_skipped", skipped),
        patch("backend.shared.helpers.utils.is_prod_branch", return_value=False),
    ]
    for p in patches:
        p.start()
    try:
        await am.execute(agent, actions, {})
    finally:
        for p in reversed(patches):
            p.stop()
    return success, skipped


async def _rows(db):
    async with db() as s:
        return (await s.execute(select(AlgoOrder))).scalars().all()


def _chase_ok():
    from backend.api.algo.chase import ChaseStatus
    return AsyncMock(return_value=SimpleNamespace(status=ChaseStatus.FILLED, detail=""))


async def test_two_agents_same_contract_second_places_nothing(db, quiet):
    chase = _chase_ok()
    close = [{"type": "close_position", "params": _CLOSE}]
    ok1, _ = await _run(_agent(1), close, chase)
    ok2, _ = await _run(_agent(2, "loss-b"), close, chase)
    assert chase.await_count == 1 and len(await _rows(db)) == 1
    assert ok1.await_count == 1 and ok2.await_count == 0
    assert quiet.alert.await_count == 1


async def test_held_close_then_plain_close_is_refused(db, quiet):
    await _row(db, status="HELD", agent_id=5, source="agent:tp")
    chase = _chase_ok()
    ok, _ = await _run(_agent(2), [{"type": "close_position", "params": _CLOSE}], chase)
    chase.assert_not_awaited()
    assert ok.await_count == 0 and len(await _rows(db)) == 1


async def test_held_path_stages_nothing_over_a_working_order(db, quiet):
    await _row(db)
    agent = _agent(2)
    agent.require_release = True
    ok, _ = await _run(agent, [{"type": "close_position", "params": _CLOSE}], _chase_ok())
    assert ok.await_count == 0 and len(await _rows(db)) == 1


async def test_same_symbol_other_product_is_not_blocked(db, quiet):
    await _row(db, product="MIS")
    chase = _chase_ok()
    ok, _ = await _run(_agent(2), [{"type": "close_position", "params": _CLOSE}], chase)
    assert chase.await_count == 1 and ok.await_count == 1


async def test_refused_close_does_not_open_the_next_leg(db, quiet):
    await _row(db)
    chase = _chase_ok()
    ok, skipped = await _run(_agent(2), [
        {"type": "close_position", "params": _CLOSE},
        {"type": "place_order", "params": {**_CLOSE, "symbol": "NIFTY27JAN25000CE",
                                           "quantity": 50}},
    ], chase)
    chase.assert_not_awaited()
    assert ok.await_count == 0 and "refused" in skipped.await_args.args[3]


async def test_chase_close_skips_only_the_held_position(db, quiet):
    from backend.api.algo import actions_live as al
    await _row(db)
    chase = _chase_ok()
    rows = [dict(account=ACCT, tradingsymbol=s, exchange="NFO", quantity=-50,
                 product="NRML", last_price=10.0) for s in (SYM, "NIFTY27JAN24000PE")]
    patches = _broker_side(chase)
    for p in patches:
        p.start()
    try:
        with ledger() as led:
            await al._chase_build_tasks(_agent(2), rows)
        await asyncio.sleep(0)
    finally:
        for p in reversed(patches):
            p.stop()
    assert chase.call_count == 1 and chase.call_args.kwargs["symbol"].endswith("PE")
    assert led.placed == 1 and led.foreign == 1


# ── a refusal gives the fire back ──────────────────────────────────────────

def _fire():
    agent = SimpleNamespace(
        id=1, slug="loss-a", status="active", last_triggered_at=None,
        trigger_count=0, condition_first_true_at=None)
    match = {"metric": "pnl", "scope": "positions.any_acct", "account": ACCT,
             "value": -5, "row": {}}
    entry = {"new_status": "completed", "fire_matches": [match], "latched_matches": [match]}
    return agent, entry, agent_engine._latch_key(agent.slug, match)


async def _settle(agent, entry, foreign, placed, opened=0):
    led = order_inflight.Ledger(foreign=foreign, placed=placed, refused=foreign, opened=opened)
    session = AsyncMock()
    session.__aenter__.return_value = session
    with patch.object(agent_engine_refusal, "async_session", return_value=session), \
         patch("backend.api.algo.events.log_event", AsyncMock()) as log:
        await agent_engine_refusal.settle_refusal(agent, entry, led, None)
    return session, log


async def test_refused_fire_releases_latch_cooldown_and_one_shot():
    agent, entry, key = _fire()
    agent_engine_refusal.REFUSED_KEYS.clear()
    agent_engine._V2_LATCH[key] = {"ts": datetime.now(timezone.utc), "val": -5}
    session, log = await _settle(agent, entry, foreign=1, placed=0)
    assert key not in agent_engine._V2_LATCH
    values = session.execute.await_args.args[0].compile().params
    assert values["status"] == "active" and values["last_triggered_at"] is None
    assert log.await_args.args[1] == "latch_released"
    # the retry acts without announcing the same breach again
    assert agent_engine_refusal.is_refused_retry(agent, entry)
    await _settle(agent, entry, foreign=0, placed=1)
    assert not agent_engine_refusal.is_refused_retry(agent, entry)


async def test_fire_that_opened_a_position_stays_consumed():
    agent, entry, key = _fire()
    agent_engine_refusal.REFUSED_KEYS.clear()
    agent_engine._V2_LATCH[key] = {"ts": datetime.now(timezone.utc), "val": -5}
    session, _ = await _settle(agent, entry, foreign=1, placed=1, opened=1)
    assert key in agent_engine._V2_LATCH
    session.execute.assert_not_awaited()


async def test_partly_refused_close_still_gives_the_fire_back():
    agent, entry, key = _fire()
    agent_engine_refusal.REFUSED_KEYS.clear()
    agent_engine._V2_LATCH[key] = {"ts": datetime.now(timezone.utc), "val": -5}
    session, _ = await _settle(agent, entry, foreign=1, placed=1)
    assert key not in agent_engine._V2_LATCH
    values = session.execute.await_args.args[0].compile().params
    assert values["status"] == "active"


async def test_successful_retry_survives_a_restart():
    from backend.shared.helpers.session_anchor import session_date_of
    agent, entry, key = _fire()
    agent_engine_refusal.REFUSED_KEYS.clear()
    _, released = await _settle(agent, entry, foreign=1, placed=0)
    _, taken = await _settle(agent, entry, foreign=0, placed=1)
    assert taken.await_args.args[1] == "latch_taken"
    now = datetime.now(timezone.utc)
    agent_engine._V2_LATCH.pop(key, None)
    agent_engine._hydrate_latch_from_rows(
        [(agent.slug, c.await_args.args[3], now) for c in (released, taken)],
        today=session_date_of(now))
    assert key in agent_engine._V2_LATCH
    agent_engine._V2_LATCH.pop(key, None)


async def test_session_reset_forgets_refused_keys():
    agent_engine_refusal.REFUSED_KEYS.add(("a", "m", "s", "k"))
    saved, latch = agent_engine._V2_LAST_RESET_DATE, dict(agent_engine._V2_LATCH)
    try:
        agent_engine._V2_LAST_RESET_DATE = None
        agent_engine._maybe_reset_v2_state(datetime.now().date(), live=True)
        assert not agent_engine_refusal.REFUSED_KEYS
    finally:
        agent_engine._V2_LAST_RESET_DATE = saved
        agent_engine._V2_LATCH.update(latch)


async def test_fill_after_the_book_was_read_still_holds(db):
    from backend.api.algo import chase_state
    read_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    row = await _row(db, status="FILLED", filled_quantity=50)
    assert await _busy(read_at=read_at) is None
    chase_state._ch_mark_chase_active(row.id)
    chase_state._ch_mark_chase_inactive(row.id)
    try:
        assert (await _busy(read_at=read_at)).order_id == row.id
        assert await _busy(read_at=datetime.now(timezone.utc) + timedelta(seconds=1)) is None
        assert await _busy() is None
    finally:
        chase_state._ENDED.clear()


async def test_second_agent_does_not_repeat_a_close_that_just_filled(db, quiet):
    from backend.api.algo import chase_state
    from backend.api.algo.chase import ChaseStatus

    async def fill(**kw):
        chase_state._ch_mark_chase_active(kw["algo_order_id"])
        async with db() as s:
            row = await s.get(AlgoOrder, kw["algo_order_id"])
            row.status, row.filled_quantity = "FILLED", 50
            await s.commit()
        chase_state._ch_mark_chase_inactive(kw["algo_order_id"])
        return SimpleNamespace(status=ChaseStatus.FILLED, detail="")

    chase = AsyncMock(side_effect=fill)
    close = [{"type": "close_position", "params": _CLOSE}]
    try:
        await _run(_agent(1), close, chase)
        await _run(_agent(2, "loss-b"), close, chase)
        assert chase.await_count == 1 and len(await _rows(db)) == 1
    finally:
        chase_state._ENDED.clear()


async def test_case_of_product_and_exchange_does_not_matter(db):
    await _row(db, product="MIS")
    assert await position_busy(ACCT.lower(), "nfo", SYM.lower(), "mis") is not None


async def test_operator_cancel_suppression_is_not_a_success(db, quiet):
    from backend.api.algo import actions_live as al
    agent = _agent(2)
    agent.require_release = True
    with patch.object(al, "_al_agent_close_recently_cancelled_this_session",
                      AsyncMock(return_value=True)):
        ok, _ = await _run(agent, [{"type": "close_position", "params": _CLOSE}], _chase_ok())
    assert ok.await_count == 0


async def test_hydration_does_not_relatch_a_refused_fire():
    agent, entry, key = _fire()
    now = datetime.now(timezone.utc)
    from backend.shared.helpers.session_anchor import session_date_of
    agent_engine._V2_LATCH.pop(key, None)
    agent_engine._hydrate_latch_from_rows([
        (agent.slug, {"latched_matches": entry["latched_matches"]}, now),
        (agent.slug, {"released_matches": entry["latched_matches"]}, now),
    ], today=session_date_of(now))
    assert key not in agent_engine._V2_LATCH


async def test_refused_then_freed_acts_on_the_next_fire(db, quiet):
    """Through the engine's own dispatch: refused keeps the latch and cooldown
    free, the retry sends no second breach alert, and it acts once free."""
    holder = await _row(db)
    agent = SimpleNamespace(
        id=2, slug="loss-b", name="loss-b", kind="cycle", status="active",
        last_triggered_at=None, trigger_count=0, condition_first_true_at=None,
        actions=[{"type": "close_position", "params": _CLOSE}], events=[],
        trade_mode="live")
    match = {"metric": "pnl", "scope": "positions.total", "account": ACCT,
             "value": -5, "row": {}}
    entry = {"agent": agent, "matches": [match], "latched_matches": [match],
             "fire_matches": [match], "result": MagicMock(), "sim_mode": False,
             "new_status": "cooldown", "bypass_schedule": False}
    key = agent_engine._latch_key(agent.slug, match)
    agent_engine_refusal.REFUSED_KEYS.clear()
    chase = _chase_ok()
    session = AsyncMock()
    session.__aenter__.return_value = session
    alert = AsyncMock(return_value=True)
    from backend.api.algo import actions as am
    patches = _broker_side(chase) + [
        patch.object(am, "_resolve_mode", return_value="live"),
        patch.object(am, "_exchange_gate_passes", return_value=(True, "")),
        patch.object(am, "_log_action_success", AsyncMock()),
        patch("backend.shared.helpers.utils.is_prod_branch", return_value=False),
        patch.object(agent_engine, "async_session", return_value=session),
        patch.object(agent_engine_refusal, "async_session", return_value=session),
        patch.object(agent_engine, "_v2_send_rich_alert", alert),
        patch.object(agent_engine, "dispatch", AsyncMock()),
        patch.object(agent_engine, "_resolve_agent_mode_bare", AsyncMock(return_value="live")),
        patch("backend.api.algo.events.log_event", AsyncMock()),
    ]
    for p in patches:
        p.start()
    try:
        async def fire():
            agent_engine._V2_LATCH[key] = {"ts": datetime.now(timezone.utc), "val": -5}
            await agent_engine._ae_dispatch_survivor_entry(
                entry, datetime.now(timezone.utc), {}, None)

        await fire()
        assert key not in agent_engine._V2_LATCH and chase.await_count == 0
        await fire()
        assert alert.await_count == 1 and chase.await_count == 0
        async with db() as s:
            (await s.get(AlgoOrder, holder.id)).status = "CANCELLED"
            await s.commit()
        await fire()
        assert chase.await_count == 1 and key in agent_engine._V2_LATCH
    finally:
        for p in reversed(patches):
            p.stop()
        agent_engine._V2_LATCH.pop(key, None)


async def test_postback_fill_after_the_read_holds(db):
    """No chase involved: `filled_at` from postback / poll is enough."""
    now = datetime.now(timezone.utc)
    await _row(db, status="FILLED", filled_quantity=50, filled_at=now)
    assert await _busy(read_at=now - timedelta(seconds=5)) is not None
    assert await _busy(read_at=now + timedelta(seconds=5)) is None


async def test_release_waits_out_a_fresh_fill(db, quiet):
    held = await _row(db, status="HELD")
    await _row(db, status="FILLED", filled_quantity=50,
               filled_at=datetime.now(timezone.utc))
    assert await release_refusal(held, "agent_close") is not None


async def test_busy_release_is_retried_without_a_failure_alert():
    from backend.api.background_tasks import order_tasks
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    row = SimpleNamespace(
        id=7, agent_id=1, account=ACCT, symbol=SYM, exchange="NFO",
        transaction_type="BUY", quantity=50,
        hold_json='{"category": "agent_close", "auto_release_at": "%s"}' % past)
    rows, agent = MagicMock(), MagicMock()
    rows.scalars.return_value.all.return_value = [row]
    agent.scalar_one_or_none.return_value = SimpleNamespace(status="active")
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.execute.side_effect = [rows, agent, rows, agent]
    handler = AsyncMock(side_effect=[
        {"ok": False, "reason": "busy", "status": "HELD", "busy": True}, {"ok": True}])
    sender = MagicMock()
    with patch("backend.api.database.async_session", return_value=session), \
         patch("backend.api.algo.order_release.get_release_handler", return_value=handler), \
         patch("backend.api.algo.profit_hold.auto_release_refused",
               AsyncMock(return_value=False)), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert", sender):
        assert await order_tasks._agent_close_auto_release_sweep_once() == 0
        assert await order_tasks._agent_close_auto_release_sweep_once() == 1
    sender.assert_not_called()
    assert 7 not in order_tasks._AUTO_RELEASE_FAILED_ALERTED


async def test_take_profit_row_carries_the_parent_product(db):
    from backend.api.routes import orders_place
    parent = await _row(db, status="FILLED", product="MIS")
    tp_id, _, _ = await orders_place._opp_arm_tp_persist_row(
        parent_row_id=parent.id, parent_account=ACCT, parent_symbol=SYM,
        parent_exchange="NFO", parent_side="BUY", fill_price=10.0,
        target_pct=0.1, target_abs=None, parent_mode="live", filled_qty=50)
    async with db() as s:
        assert (await s.get(AlgoOrder, tp_id)).product == "MIS"
