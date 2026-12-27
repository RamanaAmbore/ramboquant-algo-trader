"""#127: one expiry close agent; no slug constants; the cycle's own alert.

Characterised first: with only the four old agents in the table the owner of
an exchange is still the old auto-close agent and the readiness check still
asks for the old alert + auto-close pair.
"""
import inspect
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_close_agents as ca, expiry_close_cycle_action as act
from backend.api.algo import expiry_cycle_config as cc, expiry_cycle_trigger as trig
from backend.api.algo import expiry_cycles as ec, expiry_escalation, expiry_readiness as er

IST = ZoneInfo("Asia/Kolkata")
ALGO = Path(ca.__file__).parent
CLOSES = {"mcx_winter": ("MCX", datetime(2026, 12, 29, 23, 55, tzinfo=IST)),
          "mcx_us_dst": ("MCX", datetime(2026, 6, 30, 23, 30, tzinfo=IST)),
          "nfo": ("NFO", datetime(2026, 12, 29, 15, 30, tzinfo=IST)),
          "special_session": ("MCX", datetime(2026, 12, 29, 19, 15, tzinfo=IST))}
FAR = timedelta(hours=9)


@pytest.fixture(autouse=True)
def _fresh():
    for reset in (expiry_escalation.reset_episodes, trig.reset_trigger, ca.reset):
        reset()
    act._PAPER_DONE.clear()
    yield
    for reset in (expiry_escalation.reset_episodes, trig.reset_trigger, ca.reset):
        reset()
    act._PAPER_DONE.clear()


def call(cycle, exchange="ALL", **kw):
    return {"type": cc.ACTION, "params": {"exchange": exchange, "cycle": cycle, **kw}}


def agent(i, actions, status="active", slug=None, trade_mode="live"):
    return SimpleNamespace(id=i, slug=slug or f"agent-{i}", status=status, actions=actions,
                           name=f"Agent {i}", trade_mode=trade_mode)


def old(i, slug, status="active", trade_mode="live"):
    return agent(i, [{"type": "expiry_auto_close", "params": {}}] if "auto-close" in slug else [],
                 status, slug, trade_mode)


OLD_FOUR = [old(1, "expiry-day-mcx-preclose-alert"), old(2, "expiry-day-nse-preclose-alert"),
            old(3, "expiry-day-mcx-itm-auto-close"), old(4, "expiry-day-nse-itm-auto-close")]
SINGLE = agent(10, [call(1), call(2)], slug=ca.SINGLE_AGENT_SLUG)


def _pos(exchange="MCX", symbol="GOLDM26DEC130000CE"):
    return SimpleNamespace(account="ZG0790", tradingsymbol=symbol, exchange=exchange, residual_qty=2)


# ---- owner / ids / readiness -----------------------------------------------

def test_characterise_only_the_old_agents_the_old_auto_close_agent_owns_the_exchange():
    ca.register(OLD_FOUR)
    assert ca.owner(OLD_FOUR, "MCX").slug == "expiry-day-mcx-itm-auto-close"
    assert ca.owner(OLD_FOUR, "NFO").slug == "expiry-day-nse-itm-auto-close"
    assert set(ca.readiness_rows(OLD_FOUR, "MCX")) == {"expiry-day-mcx-preclose-alert",
                                                     "expiry-day-mcx-itm-auto-close"}
    assert cc.agent_cycle(1, "MCX") is None                 # settings fallback still in force


def test_the_single_agent_owns_both_exchanges_once_it_exists():
    agents = OLD_FOUR + [SINGLE]
    assert ca.register(agents) == {}
    assert ca.owner(agents, "MCX") is SINGLE and ca.owner(agents, "NFO") is SINGLE
    assert ca.readiness_rows(agents, "MCX") == {ca.SINGLE_AGENT_SLUG: ("active", "live")}
    assert er.readiness_problems(ca.readiness_rows(agents, "MCX"), False, False) == []


def test_readiness_names_the_single_agent_when_it_is_off_or_not_live():
    off = agent(10, [call(1), call(2)], status="inactive", slug=ca.SINGLE_AGENT_SLUG)
    retired = [old(a.id, a.slug, status="inactive") for a in OLD_FOUR]
    ca.register(retired + [off])
    assert er.readiness_problems(ca.readiness_rows(retired + [off], "MCX"), False, False) == [
        f"agent {ca.SINGLE_AGENT_SLUG} is inactive"]
    paper = agent(10, [call(1), call(2)], slug=ca.SINGLE_AGENT_SLUG, trade_mode="paper")
    ca.register([paper])
    assert er.readiness_problems(ca.readiness_rows([paper], "MCX"), False, False) == [
        f"agent {ca.SINGLE_AGENT_SLUG} trade mode is 'paper', not 'live'"]
    # rollback: single agent off, old pair on -> the old pair is what is checked
    ca.register(OLD_FOUR + [off])
    assert set(ca.readiness_rows(OLD_FOUR + [off], "MCX")) == {
        "expiry-day-mcx-preclose-alert", "expiry-day-mcx-itm-auto-close"}


@pytest.mark.asyncio
async def test_refresh_caches_registers_and_survives_a_failed_read():
    now = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
    query = AsyncMock(return_value=OLD_FOUR + [SINGLE])
    assert len(await ca.refresh(now_utc=now, query=query)) == 5
    await ca.refresh(now_utc=now + timedelta(seconds=30), query=query)
    assert query.await_count == 1 and cc.config_for("NFO").agent_id == 10
    await ca.refresh(now_utc=now + timedelta(seconds=61), query=query)
    assert query.await_count == 2
    broken = AsyncMock(side_effect=RuntimeError("db down"))
    assert len(await ca.refresh(force=True, now_utc=now, query=broken)) == 5
    assert cc.config_for("MCX").agent_id == 10                        # last known kept
    with patch.object(ca, "refresh", AsyncMock(return_value=OLD_FOUR + [SINGLE])):
        assert await ca.close_agent_ids(extra=77) == [1, 2, 3, 4, 10, 77]


def test_an_invalid_spec_alerts_critical_and_runs_on_defaults():
    bad = agent(10, [call(1, start=20), call(2)], slug="mine")
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as dispatch:
        problems = ca.register([bad])
    assert "mine" in problems and dispatch.critical.call_count == 1
    assert "not valid" in dispatch.critical.call_args.args[0]
    assert cc.config_for("MCX").cycles == cc.default_cycles() and ca.owner([bad], "MCX") is bad


def test_no_module_names_an_old_agent_slug_but_the_one_registry():
    allowed = {"expiry_close_agents.py", "agent_engine_specs.py", "agent_engine_rich_alert.py",
               "agent_engine_seed_sync.py", "actions_live.py", "agent_engine.py", "expiry.py",
               "expiry_close_agent_spec.py", "actions.py", "order_hold_gate.py"}
    hits = sorted(p.name for p in ALGO.glob("*.py") if p.name not in allowed
                  and ("itm-auto-close" in p.read_text() or "preclose-alert" in p.read_text()))
    assert hits == []
    for mod in (trig, er):
        assert "expiry-day-" not in inspect.getsource(mod)


@pytest.mark.asyncio
async def test_rows_are_read_across_every_close_agent():
    src = inspect.getsource(ec._fetch_agent_rows)
    assert "close_agent_ids(extra=agent_id)" in src and "agent_id.in_(ids)" in src
    from backend.api.algo import expiry_terminal_check as tc
    src = inspect.getsource(tc._fetch_session_rows)
    assert "close_agent_ids()" in src and "Agent.slug" not in src


# ---- trigger with the single agent -----------------------------------------

async def _pass(now, exchange, close, *, agents=None, legs=None, state=None, run=None, alert=None):
    agents = agents if agents is not None else [SINGLE]
    ca.register(agents)
    load = state or AsyncMock(return_value=SimpleNamespace(
        agents={x: ca.owner(agents, x) for x in ("MCX", "NFO")}, halt=False, sim_active=False))
    scan = AsyncMock(return_value=([_pos(exchange)] if legs is None else legs, True))
    run = run or AsyncMock(return_value={exchange: 1})
    alert = alert or AsyncMock(return_value=True)
    out = await trig.expiry_cycle_trigger_once(
        now, is_prod=lambda: True, load_state=load, scan=scan, run=run, alert=alert,
        make_engine=lambda a: SimpleNamespace(agent=a),
        close_resolver=lambda x, d: close if x == exchange else close + FAR)
    return out, scan, run, alert


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(CLOSES))
async def test_both_cycles_and_both_alerts_hang_off_the_resolved_close(name):
    exchange, close_ist = CLOSES[name]
    close = close_ist.astimezone(timezone.utc)
    at = lambda mins: close - timedelta(minutes=mins)  # noqa: E731
    out, scan, run, alert = await _pass(at(80), exchange, close)
    assert out == {} and alert.await_count == 0 and scan.await_count == 0        # before T-75
    out, _scan, run, alert = await _pass(at(74), exchange, close)
    assert alert.await_args.args[1:3] == (exchange, 1) and run.await_count == 0   # cycle 1 alert
    trig.reset_trigger()
    out, _scan, run, alert = await _pass(at(69), exchange, close)
    assert run.await_count == 1 and run.await_args.args[0] is SINGLE              # cycle 1 stages
    trig.reset_trigger()
    out, _scan, run, alert = await _pass(at(28), exchange, close)
    assert alert.await_args.args[1:3] == (exchange, 2)                            # cycle 2 alert
    trig.reset_trigger()
    out, _scan, run, alert = await _pass(at(24), exchange, close)
    assert run.await_count == 1 and alert.await_count == 0
    trig.reset_trigger()
    out, scan, run, alert = await _pass(close + timedelta(minutes=1), exchange, close)
    assert out == {} and scan.await_count == 0


@pytest.mark.asyncio
async def test_alert_false_sends_no_cycle_alert_and_still_stages():
    quiet = agent(10, [call(1, alert=False), call(2, alert=False)])
    close = CLOSES["mcx_winter"][1].astimezone(timezone.utc)
    _out, _scan, run, alert = await _pass(close - timedelta(minutes=74), "MCX", close, agents=[quiet])
    assert alert.await_count == 0 and run.await_count == 0
    trig.reset_trigger()
    _out, _scan, run, alert = await _pass(close - timedelta(minutes=69), "MCX", close, agents=[quiet])
    assert alert.await_count == 0 and run.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("exchange_param,stages", [("ALL", {"MCX": 1, "NFO": 1}),
                                                   ("MCX", {"MCX": 1, "NFO": 0}),
                                                   ("NFO", {"MCX": 0, "NFO": 1})])
async def test_exchange_all_mcx_nfo_decides_what_the_agent_stages(exchange_param, stages):
    one = agent(10, [call(1, exchange_param), call(2, exchange_param)])
    for exchange in ("MCX", "NFO"):
        trig.reset_trigger()
        close = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
        _out, _scan, run, _alert = await _pass(close - timedelta(minutes=60), exchange, close,
                                               agents=[one])
        assert run.await_count == stages[exchange], exchange


@pytest.mark.asyncio
async def test_two_agents_with_different_timings_each_stage_their_own_exchange():
    mcx = agent(10, [call(1, "MCX"), call(2, "MCX")])
    nfo = agent(11, [call(1, "NFO", start=50, hold_min=15), call(2, "NFO", start=20, hold_min=5)])
    close = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
    _o, _s, run, _a = await _pass(close - timedelta(minutes=60), "MCX", close, agents=[mcx, nfo])
    assert run.await_args.args[0] is mcx
    trig.reset_trigger()
    _o, _s, run, _a = await _pass(close - timedelta(minutes=60), "NFO", close, agents=[mcx, nfo])
    assert run.await_count == 0                                    # NFO cycle 1 starts at T-50
    trig.reset_trigger()
    _o, _s, run, _a = await _pass(close - timedelta(minutes=49), "NFO", close, agents=[mcx, nfo])
    assert run.await_args.args[0] is nfo


@pytest.mark.asyncio
async def test_no_agent_for_an_exchange_stages_nothing():
    only_mcx = agent(10, [call(1, "MCX"), call(2, "MCX")])
    close = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
    _o, scan, run, _a = await _pass(close - timedelta(minutes=60), "NFO", close, agents=[only_mcx])
    assert scan.await_count == 0 and run.await_count == 0
    assert trig.blocked_reason(SimpleNamespace(agents={}, halt=False, sim_active=False),
                               "NFO") == "no expiry close agent covers NFO"


# ---- restart idempotence (order rows, not memory) ---------------------------

@pytest.mark.asyncio
async def test_a_restart_inside_a_cycle_stages_nothing_twice():
    ca.register([SINGLE])
    close = datetime(2026, 12, 29, 18, 25, tzinfo=timezone.utc)
    now = close - timedelta(minutes=60)
    leg = SimpleNamespace(account="ZG0790", tradingsymbol="GOLDM26DEC130000CE", exchange="MCX",
                          residual_qty=2, underlying="GOLDM")
    rows: list = []

    async def close_positions(legs, release_policy=None):
        for p in legs:
            rows.append(SimpleNamespace(id=len(rows) + 1, account=p.account, symbol=p.tradingsymbol,
                                        transaction_type="SELL", created_at=now, status="HELD",
                                        detail="", broker_order_id=""))
    for _restart in range(3):                    # every in-memory marker is lost each time
        trig.reset_trigger(); expiry_escalation.reset_episodes()
        engine = SimpleNamespace(close_positions=AsyncMock(side_effect=close_positions),
                                 _instruments_cache={})
        await ec.run_close_cycles(SINGLE, engine, [leg], SimpleNamespace(now=now),
                                  fetch_rows=AsyncMock(side_effect=lambda *_a: list(rows)),
                                  minutes_resolvers={"MCX": lambda c, r: 60.0},
                                  close_resolver=lambda e, d: close)
    assert len(rows) == 1


# ---- the cycle's own alert --------------------------------------------------

@pytest.mark.parametrize("mins,expect", [(76, None), (75, 1), (70.5, 1), (69.5, 1), (68.9, None),
                                         (30, 2), (24.5, 2), (23.9, None), (None, None)])
def test_alert_due_window(mins, expect):
    ca.register([SINGLE])
    assert act.alert_due(mins, "MCX") == expect


def test_alert_due_is_none_without_an_owning_agent_or_with_alert_false():
    assert act.alert_due(74, "MCX") is None
    ca.register([agent(10, [call(1, alert=False, alert_lead=0), call(2, alert_lead=0)])])
    assert act.alert_due(74, "MCX") is None and act.alert_due(25, "MCX") == 2   # lead 0: at start


@pytest.mark.asyncio
async def test_cycle_alert_lists_the_legs_once_and_says_how_it_will_be_staged():
    ca.register([SINGLE])
    now = datetime(2026, 12, 29, 22, 41, tzinfo=IST)
    render = AsyncMock(return_value=("MCX:\n  Close: GOLDM26DEC130000CE", [_pos()]))
    preflight = AsyncMock(return_value="Preflight: OK")
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as dispatch:
        assert await act.send_cycle_alert(SINGLE, "MCX", 1, 74.0, now, render=render,
                                          preflight=preflight) is True
        assert await act.send_cycle_alert(SINGLE, "MCX", 1, 73.0, now, render=render,
                                          preflight=preflight) is False        # once per cycle
        assert await act.send_cycle_alert(SINGLE, "MCX", 2, 29.0, now, render=render,
                                          preflight=preflight) is True
    first, second = (c.kwargs["extra"] for c in dispatch.critical.call_args_list)
    assert first["title"] == "MCX expiry: close cycle 1 starts soon"
    assert "Close: GOLDM26DEC130000CE" in first["body"] and "Preflight: OK" in first["body"]
    assert "no auto-release" in first["body"] and "med chase" in first["body"]
    assert "Preflight" not in second["body"] and "no auto-release" in second["body"]
    assert preflight.await_count == 1 and render.await_count == 2    # no scan once sent


@pytest.mark.asyncio
async def test_cycle_alert_is_quiet_when_nothing_closes_and_loud_when_the_scan_fails():
    ca.register([agent(10, [call(1, autorelease=True), call(2)])])
    now = datetime(2026, 12, 29, 22, 41, tzinfo=IST)
    who = agent(10, [])
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as dispatch:
        assert await act.send_cycle_alert(who, "MCX", 1, 74.0, now,
                                          render=AsyncMock(return_value=(None, []))) is False
        assert await act.send_cycle_alert(None, "MCX", 1, 74.0, now, render=AsyncMock()) is False
        assert await act.send_cycle_alert(who, "MCX", 1, 74.0, now, preflight=AsyncMock(return_value=None),
                                          render=AsyncMock(side_effect=RuntimeError("down"))) is True
    body = dispatch.critical.call_args.kwargs["extra"]["body"]
    assert "position detail unavailable" in body and "released by themselves after 30 min" in body


@pytest.mark.asyncio
async def test_the_agent_fire_itself_sends_no_generic_alert():
    from backend.api.algo import agent_engine, agent_engine_rich_alert as ra
    # the gate metric is a reminder metric, so the fire takes the reminder branch ...
    line = ra._v2_reminder_only_line(SINGLE, [{"metric": "is_expiry_close_active"}])
    assert line and line.startswith("Expiry pre-close")
    # ... whose breakdown is None for a cycle agent: the engine then sends nothing at all
    assert await ra._v2_reminder_line_with_expiry_breakdown(SINGLE, line, {}) is None
    src = inspect.getsource(agent_engine)
    branch = src[src.index("reminder_line := _v2_reminder_only_line(agent, matches)"):]
    assert "if _reminder_rb is None:" in branch[:900]
    # characterisation: a metric outside the table would take the generic breach path
    assert ra._v2_reminder_only_line(SINGLE, [{"metric": "pnl"}]) is None


# ---- the action -------------------------------------------------------------

def _context(mcx=None, nfo=None):
    return {"now": datetime(2026, 12, 29, 22, 50, tzinfo=IST), "position_rows": [],
            "segment_flags": {"mcx_open": mcx is not None, "minutes_until_mcx_close": mcx,
                              "nse_open": nfo is not None, "minutes_until_nse_close": nfo}}


@pytest.mark.asyncio
@pytest.mark.parametrize("cycle,mins,ran", [(1, 60, ["MCX"]), (2, 60, []), (2, 20, ["MCX"]),
                                            (1, 20, []), (1, 90, [])])
async def test_action_is_a_no_op_outside_its_own_cycle(cycle, mins, ran):
    inner = AsyncMock()
    with patch.object(ca, "refresh", AsyncMock(side_effect=lambda *a, **k: ca.register([SINGLE]))), \
            patch("backend.api.algo.actions_live._action_live_expiry_auto_close", inner):
        await act.action_live_expiry_close_cycle(SINGLE, _context(mcx=mins), call(cycle)["params"])
    assert [c.args[2]["exchange"] for c in inner.await_args_list] == ran


@pytest.mark.asyncio
async def test_action_only_stages_the_exchanges_its_agent_owns():
    mcx = agent(10, [call(1, "MCX"), call(2, "MCX")])
    wide = agent(11, [call(1), call(2)])
    inner = AsyncMock()
    with patch.object(ca, "refresh", AsyncMock(side_effect=lambda *a, **k: ca.register([mcx, wide]))), \
            patch("backend.api.algo.actions_live._action_live_expiry_auto_close", inner):
        await act.action_live_expiry_close_cycle(wide, _context(mcx=60, nfo=60), call(1)["params"])
        assert [c.args[2]["exchange"] for c in inner.await_args_list] == ["NFO"]
        await act.action_live_expiry_close_cycle(mcx, _context(mcx=60, nfo=60), call(1, "MCX")["params"])
    assert [c.args[2]["exchange"] for c in inner.await_args_list] == ["NFO", "MCX"]


def test_action_is_registered_live_and_gated_per_exchange():
    from backend.api.algo import actions
    assert "expiry_close_cycle" in actions.BROKER_ACTIONS
    ref = actions._LIVE_ACTION_HANDLERS["expiry_close_cycle"]
    assert (ref.module, ref.attr) == ("backend.api.algo.expiry_close_cycle_action",
                                      "action_live_expiry_close_cycle")


def test_paper_and_simulator_dry_run_once_per_call_and_only_inside_the_cycle():
    ca.register([SINGLE])
    assert act.paper_call_due(SINGLE, call(1)["params"], _context(mcx=90)) is False
    assert act.paper_call_due(SINGLE, call(1)["params"], _context(mcx=60)) is True
    assert act.paper_call_due(SINGLE, call(1)["params"], _context(mcx=55)) is False     # once
    assert act.paper_call_due(SINGLE, call(2)["params"], _context(mcx=20)) is True
    assert act.paper_call_due(SINGLE, call(1, "NFO")["params"], None) is True           # simulator
    assert act.paper_call_due(SINGLE, call(1, "NFO")["params"], None) is False
    from backend.api.algo import actions_paper, actions_sim
    for mod in (actions_paper, actions_sim):
        assert 'action_type == "expiry_close_cycle" and _cycle_due(' in inspect.getsource(mod)


# ---- a blocked cycle call (HALT / not live) ---------------------------------

@pytest.mark.parametrize("mins,alerts", [(300, 0), (60, 1), (20, 1)])
def test_a_blocked_cycle_call_alerts_only_inside_a_cycle_and_once(mins, alerts):
    ca.register([SINGLE])
    ctx = {**_context(mcx=mins), "halt_live_trading": True}
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as dispatch:
        sent = [er.alert_if_expiry_blocked(SINGLE, "expiry_close_cycle", ctx) for _ in range(2)]
        assert er.alert_if_expiry_blocked(SINGLE, "expiry_close_cycle", {**ctx, "force_paper": True}) is False
        assert er.alert_if_expiry_blocked(SINGLE, "order", ctx) is False
    assert sent == [bool(alerts), False] and dispatch.critical.call_count == alerts
    if alerts:
        assert "HALT is on" in dispatch.critical.call_args.kwargs["extra"]["body"]


def test_a_blocked_old_auto_close_still_alerts():
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as dispatch:
        assert er.alert_if_expiry_blocked(OLD_FOUR[2], "expiry_auto_close",
                                          {"halt_live_trading": True}) is True
    assert dispatch.critical.call_count == 1
