"""Sprint 9 — Replay-fired alerts must be log-only on BOTH alert paths.

This file covers the explicit-alert/condition-breach path
(`backend/api/algo/events.py:dispatch()` -> `event_agents.dispatch_rows()`
-> `_dispatch_agent()` -> `_send_channel()` -> the real low-level senders).

The rich-alert path (`agent_engine.py:_v2_send_rich_alert()`) already had
full `replay_mode` plumbing BEFORE this sprint (`_agent_execution_mode_tag`,
`_v2_build_evalresult`) and is deliberately NOT re-tested here — see
`test_alert_mode_labeling.py` for that coverage, confirmed still green by
this sprint's own gate run.

Unlike sim (which has an operator opt-in, `simulator.notify_during_run`),
replay has NO opt-in at all — a replay-originated record is ALWAYS forced
log-only downstream, regardless of any setting.
"""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import events, event_agents
from backend.api.algo.grammar_tokens import channel_log as _channel_log_mod


def _breach_agent():
    """A SimpleNamespace shaped like event_agents.BREACH_AGENT — the real
    agent `event_agents.dispatch_rows()`'s own 'log'/breach-record path
    matches against (see test_alert_golden.py / test_event_agents.py for
    the identical pattern this reuses)."""
    spec = event_agents.BREACH_AGENT
    return SimpleNamespace(slug=spec["slug"], **{k: spec[k] for k in ("conditions", "events", "actions")})


def _wire_senders(monkeypatch):
    """Patch the THREE real low-level external senders this codebase's
    channel resolvers ultimately call — alert_utils._send_telegram,
    alert_utils.send_ntfy_alert, mail_utils.send_email — plus the 'log'
    channel's own logger, and return dicts to inspect what fired."""
    import backend.shared.helpers.alert_utils as au
    import backend.shared.helpers.mail_utils as mu

    sent = {"tg": [], "ntfy": [], "mail": [], "log": []}
    monkeypatch.setattr(au, "get_alert_recipients", lambda: ["a@x.com"])
    monkeypatch.setattr(au, "_send_telegram", lambda msg, **k: sent["tg"].append(msg))
    monkeypatch.setattr(
        au, "send_ntfy_alert",
        lambda title, message, priority=None: sent["ntfy"].append((title, message, priority)),
    )
    monkeypatch.setattr(mu, "send_email", lambda *a, **k: sent["mail"].append(a))
    monkeypatch.setattr(
        _channel_log_mod, "_EVENTS_LOGGER",
        SimpleNamespace(warning=lambda msg, **k: sent["log"].append((msg, k.get("extra")))),
    )
    return sent


def _wire_live_env(monkeypatch):
    """Minimal 'everything is enabled, on main branch' setup shared by
    every full round-trip test in this file."""
    import backend.shared.helpers.utils as u

    monkeypatch.setattr(u, "_RESOLVED_DEPLOY_BRANCH", "main")
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    monkeypatch.setattr("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main")
    monkeypatch.setattr(u, "is_enabled", lambda cap: True)
    monkeypatch.setattr(events, "is_enabled", lambda cap: True)


async def _run_round_trip(monkeypatch, *, sim_mode=False, replay_mode=False):
    """Shared round-trip driver: events.dispatch() -> capture the
    'ALERT recorded' extra -> feed it through event_agents.dispatch_rows()
    (the REAL entry point log_store.py's flush loop uses in production,
    unlike test_alert_golden.py's lower-level event_agents.dispatch()) ->
    real channel sends. Returns the `sent` dict built by `_wire_senders`.
    """
    _wire_live_env(monkeypatch)
    sent = _wire_senders(monkeypatch)
    monkeypatch.setattr(events, "_log_event", AsyncMock())

    firing_agent = SimpleNamespace(
        id=42, name="Account funds gone negative", slug="loss-funds", tier="critical",
        events=[
            {"channel": "telegram", "enabled": True},
            {"channel": "ntfy", "enabled": True},
            {"channel": "email", "enabled": True},
            {"channel": "log", "enabled": True},
        ],
    )
    eval_result = events.EvalResult(triggered=True, condition_text="cash < 0", detail={})

    info_calls = []
    monkeypatch.setattr(events.logger, "info", lambda msg, **kw: info_calls.append(kw.get("extra")))

    await events.dispatch(firing_agent, eval_result, sim_mode=sim_mode, replay_mode=replay_mode)
    assert len(info_calls) == 1, "messageless channels must share exactly one record"
    extra = info_calls[0]

    assert extra["sim_mode"] is sim_mode
    assert extra["replay_mode"] is replay_mode

    rec = {
        "ts": datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc), "level": "INFO",
        "logger": "backend.api.algo.events", "message": "x", "tags": ["info", "agent"],
        "extra": extra,
    }

    async def load():
        return [_breach_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    await event_agents.dispatch_rows([rec])
    return sent, extra


# ═══════════════════════════════════════════════════════════════════════════
#  1. Replay end-to-end: dispatch() -> dispatch_rows() -> zero external sends
# ═══════════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_replay_mode_true_never_reaches_external_channels(monkeypatch):
    """A replay-fired record carries extra['replay_mode']=True, and once
    it flows through the REAL dispatch_rows() entry point, none of the
    three external senders (telegram/ntfy/email) are ever invoked — only
    the 'log' channel fires."""
    sent, extra = await _run_round_trip(monkeypatch, sim_mode=False, replay_mode=True)

    assert sent["tg"] == [], "telegram must never fire for a replay-mode record"
    assert sent["ntfy"] == [], "ntfy must never fire for a replay-mode record"
    assert sent["mail"] == [], "email must never fire for a replay-mode record"
    assert len(sent["log"]) == 1, "the log channel must still fire"


@pytest.mark.asyncio
async def test_replay_mode_log_line_is_tagged_replay_not_sim(monkeypatch):
    """The log channel's own rendered line must say [REPLAY], never
    [SIM], for a replay-mode fire."""
    sent, extra = await _run_round_trip(monkeypatch, sim_mode=False, replay_mode=True)

    msg, log_extra = sent["log"][0]
    assert msg.startswith("[REPLAY] ALERT ")
    assert "[SIM]" not in msg
    assert log_extra["replay_mode"] is True
    assert log_extra["sim_mode"] is False


@pytest.mark.asyncio
async def test_replay_log_only_forced_even_with_sim_notify_during_run_on(monkeypatch):
    """Replay has NO opt-in, unlike sim. Even when
    simulator.notify_during_run would allow a sim run to notify
    externally, a replay-mode record is STILL forced log-only."""
    _wire_live_env(monkeypatch)
    sent = _wire_senders(monkeypatch)
    # Simulate the operator-facing setting being ON — sim would be
    # allowed to notify externally if this were a sim record.
    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: True)

    rec = {
        "ts": datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc), "level": "INFO",
        "logger": "backend.api.algo.events", "message": "x", "tags": ["info", "agent"],
        "extra": {
            "tags": ["agent"], "alert_event": "breach", "agent_slug": "loss-funds",
            "agent_name": "Account funds gone negative", "condition_text": "cash < 0",
            "channels": [
                {"channel": "telegram", "enabled": True, "gate": True},
                {"channel": "log", "enabled": True, "gate": True,
                 "log_line": "[REPLAY] ALERT [loss-funds]: Account funds gone negative — cash < 0",
                 "log_agent_slug": "loss-funds", "log_sim_mode": False, "log_replay_mode": True},
            ],
            "telegram_body": "Alert — Account funds gone negative",
            "ntfy_body": "Alert — Account funds gone negative",
            "email_subject": "RamboQuant Agent: Account funds gone negative",
            "email_body": "<html>cash</html>", "sim_mode": False, "replay_mode": True,
        },
    }

    async def load():
        return [_breach_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    await event_agents.dispatch_rows([rec])

    assert sent["tg"] == [], "replay must stay log-only even with notify_during_run=True"
    assert len(sent["log"]) == 1


# ═══════════════════════════════════════════════════════════════════════════
#  2. Regression — sim_mode's existing opt-in behaviour is unaffected
# ═══════════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_sim_mode_true_replay_false_notify_off_regression(monkeypatch):
    """sim_mode=True, replay_mode=False, notify_during_run=False (the
    default) — unaffected by this sprint: external channels stay dark,
    exactly as before."""
    _wire_live_env(monkeypatch)
    sent = _wire_senders(monkeypatch)
    monkeypatch.setattr(events, "_log_event", AsyncMock())
    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: False)

    firing_agent = SimpleNamespace(
        id=42, name="Account funds gone negative", slug="loss-funds", tier="critical",
        events=[{"channel": "telegram", "enabled": True}, {"channel": "log", "enabled": True}],
    )
    eval_result = events.EvalResult(triggered=True, condition_text="cash < 0", detail={})
    info_calls = []
    monkeypatch.setattr(events.logger, "info", lambda msg, **kw: info_calls.append(kw.get("extra")))

    await events.dispatch(firing_agent, eval_result, sim_mode=True, replay_mode=False)
    extra = info_calls[0]
    assert extra["sim_mode"] is True
    assert extra["replay_mode"] is False

    rec = {"ts": datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc), "level": "INFO",
           "logger": "backend.api.algo.events", "message": "x", "tags": ["info", "agent"],
           "extra": extra}

    async def load():
        return [_breach_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    await event_agents.dispatch_rows([rec])

    assert sent["tg"] == [], "sim with notify off must stay dark (unchanged behaviour)"
    assert len(sent["log"]) == 1
    msg = sent["log"][0][0]
    assert msg.startswith("[SIM] ")


@pytest.mark.asyncio
async def test_sim_mode_true_replay_false_notify_on_regression(monkeypatch):
    """sim_mode=True, replay_mode=False, notify_during_run=True —
    unaffected by this sprint: sim's existing opt-in still allows
    external delivery."""
    _wire_live_env(monkeypatch)
    sent = _wire_senders(monkeypatch)
    monkeypatch.setattr(events, "_log_event", AsyncMock())
    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: True)

    firing_agent = SimpleNamespace(
        id=42, name="Account funds gone negative", slug="loss-funds", tier="critical",
        events=[{"channel": "telegram", "enabled": True}, {"channel": "log", "enabled": True}],
    )
    eval_result = events.EvalResult(triggered=True, condition_text="cash < 0", detail={})
    info_calls = []
    monkeypatch.setattr(events.logger, "info", lambda msg, **kw: info_calls.append(kw.get("extra")))

    await events.dispatch(firing_agent, eval_result, sim_mode=True, replay_mode=False)
    extra = info_calls[0]
    assert extra["sim_mode"] is True
    assert extra["replay_mode"] is False

    rec = {"ts": datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc), "level": "INFO",
           "logger": "backend.api.algo.events", "message": "x", "tags": ["info", "agent"],
           "extra": extra}

    async def load():
        return [_breach_agent()]

    monkeypatch.setattr(event_agents, "load_agents", load)
    await event_agents.dispatch_rows([rec])

    assert len(sent["tg"]) == 1, (
        "sim with notify_during_run=True must still reach telegram (unchanged opt-in behaviour)"
    )
    assert "[SIM]" in sent["tg"][0]
    assert "[REPLAY]" not in sent["tg"][0]


# ═══════════════════════════════════════════════════════════════════════════
#  3. Regression — plain live (sim_mode=False, replay_mode=False) unaffected
# ═══════════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_live_mode_unaffected_full_round_trip(monkeypatch):
    """Plain live fire (both flags False) must behave exactly as before
    this sprint — telegram/ntfy/email all fire."""
    sent, extra = await _run_round_trip(monkeypatch, sim_mode=False, replay_mode=False)

    assert len(sent["tg"]) == 1
    assert len(sent["ntfy"]) == 1
    assert len(sent["mail"]) == 1
    assert len(sent["log"]) == 1
    msg = sent["log"][0][0]
    assert not msg.startswith("[SIM]")
    assert not msg.startswith("[REPLAY]")


# ═══════════════════════════════════════════════════════════════════════════
#  4. dispatch_rows() row-level — replay forces _log_only regardless of the
#     simulator.notify_during_run setting (no opt-in at all for replay)
# ═══════════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_dispatch_rows_forces_log_only_for_replay_regardless_of_sim_setting(monkeypatch):
    """Direct row-level test of dispatch_rows()'s own gating logic,
    mirroring the existing test_simulated_records_are_skipped_unless_
    switch_on pattern (test_event_agents.py) for sim — but replay has NO
    equivalent escape hatch: _log_only is forced True even when
    simulator.notify_during_run is True."""
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    monkeypatch.setattr("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main")
    seen = []

    async def load():
        return [SimpleNamespace(slug="x")]

    async def capture(records, agents):
        seen.extend(records)
        return 0

    monkeypatch.setattr(event_agents, "load_agents", load)
    monkeypatch.setattr(event_agents, "dispatch", capture)

    def _rec(**extra):
        base = {"replay_mode": True}
        base.update(extra)
        return {"ts": datetime(2026, 10, 6, 4, 45, 30, tzinfo=timezone.utc), "level": "INFO",
                "tags": ["agent"], "extra": base}

    replay_row = _rec()
    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: True)
    await event_agents.dispatch_rows([replay_row])
    assert len(seen) == 1 and seen[0]["_log_only"] is True, (
        "replay has no opt-in — notify_during_run=True must not rescue it"
    )

    seen.clear()
    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: False)
    await event_agents.dispatch_rows([replay_row])
    assert len(seen) == 1 and seen[0]["_log_only"] is True


@pytest.mark.asyncio
async def test_dispatch_rows_sim_only_record_unaffected_by_replay_gate(monkeypatch):
    """A pure sim record (replay_mode absent/False) must still follow
    ONLY the pre-existing sim gate — confirms the new replay check is
    additive, not a behaviour change for sim's own records."""
    from backend.shared.helpers import utils as u
    monkeypatch.setattr(u, "config", {"deploy_branch": "main"})
    monkeypatch.setattr("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main")
    seen = []

    async def load():
        return [SimpleNamespace(slug="x")]

    async def capture(records, agents):
        seen.extend(records)
        return 0

    monkeypatch.setattr(event_agents, "load_agents", load)
    monkeypatch.setattr(event_agents, "dispatch", capture)

    sim_row = {"ts": datetime(2026, 10, 6, 4, 45, 30, tzinfo=timezone.utc), "level": "INFO",
               "tags": ["agent"], "extra": {"sim_mode": True}}

    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: False)
    await event_agents.dispatch_rows([sim_row])
    assert seen[0]["_log_only"] is True
    seen.clear()

    monkeypatch.setattr(event_agents, "_sim_notify_allowed", lambda: True)
    await event_agents.dispatch_rows([sim_row])
    assert seen[0]["_log_only"] is False


# ═══════════════════════════════════════════════════════════════════════════
#  5. Precedence — replay wins when both sim_mode and replay_mode are set
# ═══════════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_both_sim_and_replay_true_replay_wins_tag(monkeypatch):
    """If both flags are somehow set (mutually exclusive in practice),
    the explicit-alert path's log tag must say [REPLAY], not [SIM] —
    same precedence the rich-alert path's _build_tg_warning_block /
    _build_email_banners / dispatch_payload already use."""
    sent, extra = await _run_round_trip(monkeypatch, sim_mode=True, replay_mode=True)

    msg, log_extra = sent["log"][0]
    assert msg.startswith("[REPLAY] ")
    assert "[SIM]" not in msg
    # Both flags are still stamped onto extra/log_extra for forensic
    # visibility — only the TAG TEXT picks one winner.
    assert extra["sim_mode"] is True
    assert extra["replay_mode"] is True
    assert log_extra["sim_mode"] is True
    assert log_extra["replay_mode"] is True
    # Both-set still forces log-only (replay's own unconditional rule).
    assert sent["tg"] == []
    assert sent["ntfy"] == []
    assert sent["mail"] == []


@pytest.mark.asyncio
async def test_classify_recorded_channel_replay_wins_over_sim_directly():
    """Unit-level precedence check on _classify_recorded_channel itself
    (no dispatch_rows round trip needed) — replay wins the log tag."""
    agent = SimpleNamespace(id=1, slug="x", name="X", tier="high")
    eval_result = events.EvalResult(triggered=True, condition_text="c", detail={})
    ch = {"channel": "log", "enabled": True}

    result = events._classify_recorded_channel(
        ch, agent, eval_result, "c", "", sim_mode=True, replay_mode=True,
    )
    assert result is not None
    _msg, rec_ch = result
    assert rec_ch["log_line"].startswith("[REPLAY] ALERT ")
    assert "[SIM]" not in rec_ch["log_line"]
    assert rec_ch["log_sim_mode"] is True
    assert rec_ch["log_replay_mode"] is True


def test_classify_recorded_channel_sim_only_tag_unchanged():
    """Regression: sim-only (replay_mode default False) keeps the exact
    pre-sprint [SIM] tag text."""
    agent = SimpleNamespace(id=1, slug="x", name="X", tier="high")
    eval_result = events.EvalResult(triggered=True, condition_text="c", detail={})
    ch = {"channel": "log", "enabled": True}

    result = events._classify_recorded_channel(
        ch, agent, eval_result, "c", "", sim_mode=True,
    )
    _msg, rec_ch = result
    assert rec_ch["log_line"] == "[SIM] ALERT [x]: X — c"
    assert rec_ch["log_replay_mode"] is False


def test_classify_recorded_channel_live_tag_unchanged():
    """Regression: live (both flags False/default) keeps the exact
    pre-sprint no-tag text."""
    agent = SimpleNamespace(id=1, slug="x", name="X", tier="high")
    eval_result = events.EvalResult(triggered=True, condition_text="c", detail={})
    ch = {"channel": "log", "enabled": True}

    result = events._classify_recorded_channel(ch, agent, eval_result, "c", "", sim_mode=False)
    _msg, rec_ch = result
    assert rec_ch["log_line"] == "ALERT [x]: X — c"
    assert rec_ch["log_sim_mode"] is False
    assert rec_ch["log_replay_mode"] is False


# ═══════════════════════════════════════════════════════════════════════════
#  6. _emit_breach_record / _log_event — replay_mode threaded onto extra,
#     never forwarded to agent_event_queue.enqueue() (no AgentEvent column)
# ═══════════════════════════════════════════════════════════════════════════

def test_emit_breach_record_stamps_replay_mode_onto_extra():
    agent = SimpleNamespace(slug="x", name="X", id=1, tier="high")
    with patch.object(events, "logger") as logger_mock:
        events._emit_breach_record(
            agent, "", "cash < 0", [{"channel": "ntfy", "enabled": True}],
            "tg body", "ntfy body", "subject", "<p>body</p>", False, replay_mode=True,
        )
    _, kwargs = logger_mock.info.call_args
    assert kwargs["extra"]["replay_mode"] is True
    assert kwargs["extra"]["sim_mode"] is False


@pytest.mark.asyncio
async def test_log_event_does_not_forward_replay_mode_to_enqueue():
    """replay_mode is accepted by _log_event()/log_event() but must NOT
    be passed to agent_event_queue.enqueue() — AgentEvent has no
    replay_mode column today (Sprint 18 adds a persisted mode column);
    passing an unknown kwarg would raise at flush time."""
    from backend.api.algo.events import _log_event

    agent = SimpleNamespace(id=1)
    with patch('backend.api.algo.events.agent_event_queue') as mock_queue:
        mock_queue.enqueue = AsyncMock()
        await _log_event(agent, "triggered", "test", {}, sim_mode=False, replay_mode=True)

        mock_queue.enqueue.assert_called_once()
        call_kwargs = mock_queue.enqueue.call_args[1]
        assert "replay_mode" not in call_kwargs
        assert call_kwargs["sim_mode"] is False


@pytest.mark.asyncio
async def test_log_event_wrapper_threads_replay_mode():
    from backend.api.algo.events import log_event

    agent = SimpleNamespace(id=1)
    with patch('backend.api.algo.events._log_event', new_callable=AsyncMock) as mock_log:
        await log_event(agent, "triggered", "test cond", {"detail": 1}, replay_mode=True)

        mock_log.assert_called_once_with(
            agent, "triggered", "test cond", {"detail": 1}, sim_mode=False, replay_mode=True,
            mode=None,
        )


# ═══════════════════════════════════════════════════════════════════════════
#  7. _build_dispatch_bodies / _build_dispatch_email_body — replay banner
# ═══════════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_build_dispatch_email_body_replay_banner(monkeypatch):
    """_build_dispatch_email_body must render the REPLAY banner (not the
    SIMULATOR one) when replay_mode=True — this is the real behavioural
    effect of the sim_mode PARAMETER (sim_tag itself is dead weight)."""
    from backend.api.algo.events import _build_dispatch_email_body

    html = _build_dispatch_email_body(
        agent_name="MyAgent", agent_id=1, sim_tag="REPLAY ", branch="main",
        branch_tag="", ist_display="2026-07-26 10:00", condition_text="loss > 5000",
        sim_mode=False, replay_mode=True,
    )
    assert "REPLAY" in html.upper()


@pytest.mark.asyncio
async def test_build_dispatch_bodies_threads_replay_mode_to_dispatch_payload(monkeypatch):
    """_build_dispatch_bodies must pass replay_mode through to
    dispatch_payload() so telegram/ntfy bodies carry the [REPLAY] bracket
    (dispatch_payload()'s own, already-shipped mechanism)."""
    from backend.api.algo.events import _build_dispatch_bodies

    agent = SimpleNamespace(name="MyAgent", id=1)
    tg_body, ntfy_body, email_subject, email_body = _build_dispatch_bodies(
        "loss > 5000", agent, "REPLAY ", "main", "", "2026-07-26 10:00", False,
        replay_mode=True,
    )
    assert "[REPLAY]" in tg_body
    assert "[REPLAY]" in ntfy_body
