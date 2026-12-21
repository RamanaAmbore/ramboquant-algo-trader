"""Facade identity for the event_agents -> event_agent_renderers split (no behaviour change)."""
import subprocess
import sys

import pytest

from backend.api.algo import event_agent_renderers as R
from backend.api.algo import event_agents as EA

_NAMES = [
    "_render_fill", "_render_chase_cancel", "_render_partial_gtt", "_render_template_attach",
    "_render_order_failure", "_template_guard_message", "_render_template_guard",
    "_template_attach_fail_message", "_render_attach_fail", "_render_order_correction",
    "_render_mcp_ping", "_render_deploy_sync", "_render_rich_alert", "_render_summary",
    "_render_breach", "_render_market_status", "_render_agent_close_hold",
    "_render_broker_login_blocked", "_render_order_cancelled", "_render_gtt_not_accepted",
    "_render_error", "_order_scope_trigger_known",
]


@pytest.mark.parametrize("name", _NAMES)
def test_facade_reexports_same_object(name):
    assert getattr(EA, name) is getattr(R, name)


def test_registry_holds_renderer_objects():
    assert EA.RENDERS["fill"] is R._render_fill
    assert EA.RENDERS["generic_notice"] is R._render_deploy_sync
    assert EA.RENDERS["error"] is R._render_error


def test_renderers_module_does_not_import_facade():
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(R))
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            assert "event_agents" != (n.module or "").rsplit(".", 1)[-1]
            assert not any(a.name == "event_agents" for a in n.names)


def test_renderers_import_fresh_interpreter():
    r = subprocess.run([sys.executable, "-c", "import backend.api.algo.event_agent_renderers"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
