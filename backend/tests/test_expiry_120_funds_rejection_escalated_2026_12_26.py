"""#120 (G10): a funds / margin rejection on an expiry-day close must reach
the operator at once.

Characterised first: the chase classifies a margin rejection as
non-recoverable and ends (`_ch_rejection_is_recoverable` False), with only the
ordinary order-failure alert, which the alert cooldown can swallow. Nothing
action-required was sent until the T-10 alert. The rejection now sends one
action-required expiry alert per account and symbol per day, from both
rejection paths (broker status REJECTED, and a rejection raised at placement).
Order behaviour is pinned unchanged: still non-recoverable, no extra retry.
"""
import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.api.algo import chase as _c
from backend.api.algo import chase_errors, chase_poll, expiry_escalation
from backend.api.algo import expiry_funds_rejection as fr

CE = "GOLDM26DEC130000CE"
MSG = "Insufficient funds. Required margin is 81234.50 but available margin is 1200.00"


def _cfg(expiry=True, level="high", intent="close"):
    return SimpleNamespace(intent=intent, level=level, exchange="MCX", max_attempts=10, variety="regular",
                           rejection_hold_policy={"x": 1} if expiry else None,
                           rejection_hold_close_time_utc=None)


@pytest.fixture
def alerts():
    expiry_escalation.reset_episodes()
    sent: list = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: sent.append(extra)
        yield sent
    expiry_escalation.reset_episodes()


def test_characterise_a_margin_rejection_is_not_recoverable():
    assert _c._ch_rejection_is_recoverable(MSG) is False
    assert _c._ch_is_recoverable_error(Exception(MSG)) is False


@pytest.mark.parametrize("level", ["high", "med"])
def test_expiry_close_funds_rejection_sends_one_action_required_alert(alerts, level):
    assert fr.escalate_funds_rejection(_cfg(level=level), "ZG0790", CE, "BUY", 10, MSG) is True
    assert fr.escalate_funds_rejection(_cfg(level=level), "ZG0790", CE, "BUY", 10, MSG) is False
    assert len(alerts) == 1
    a = alerts[0]
    assert a["action_required"] is True and a["priority"] == "urgent"
    assert CE in a["body"] and "Add funds" in a["body"] and "ZG0790" not in a["body"]


def test_another_account_or_symbol_is_its_own_alert(alerts):
    fr.escalate_funds_rejection(_cfg(), "ZG0790", CE, "BUY", 10, MSG)
    fr.escalate_funds_rejection(_cfg(), "ZJ6294", CE, "BUY", 10, MSG)
    fr.escalate_funds_rejection(_cfg(), "ZG0790", CE.replace("CE", "PE"), "BUY", 10, MSG)
    assert len(alerts) == 3


@pytest.mark.parametrize("cfg,msg", [
    (_cfg(expiry=False), MSG),                              # an ordinary close chase
    (_cfg(intent="open"), MSG),                             # not a close
    (_cfg(), "The price is outside the circuit range"),     # not funds
    (_cfg(), None),
])
def test_other_rejections_and_other_chases_are_not_escalated(alerts, cfg, msg):
    assert fr.escalate_funds_rejection(cfg, "ZG0790", CE, "BUY", 10, msg) is False
    assert alerts == []


def test_escalation_never_raises(alerts):
    with patch.object(expiry_escalation, "send_expiry_action_alert", side_effect=RuntimeError("x")):
        assert fr.escalate_funds_rejection(_cfg(), "ZG0790", CE, "BUY", 10, MSG) is False


def test_broker_rejected_status_escalates_and_still_aborts(alerts):
    result = SimpleNamespace(status=None, detail="")
    with patch.object(_c, "spawn_retained", lambda coro: coro.close()), \
            patch("backend.shared.helpers.alert_utils.send_order_failure_alert", MagicMock()):
        signal, _ = chase_poll._ch_poll_handle_rejected(
            result, {"status_message": MSG}, 1, 10, "ZG0790", CE, "BUY", 10, "B1",
            _cfg(), 5, lambda *a, **k: None)
    assert signal == "rejected" and result.status == _c.ChaseStatus.FAILED     # unchanged
    assert len(alerts) == 1 and "funds" in alerts[0]["title"]


def test_both_rejection_paths_call_the_escalation():
    assert "escalate_funds_rejection(cfg, account, symbol, transaction_type, quantity, status_msg)" \
        in inspect.getsource(chase_poll._ch_poll_handle_rejected)
    assert "escalate_funds_rejection(cfg, account, symbol, transaction_type, quantity, str(exc))" \
        in inspect.getsource(chase_errors._ch_handle_attempt_error)
