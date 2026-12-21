"""agent_engine facade re-exports the names moved to the split-2 modules."""
import ast
import importlib
from pathlib import Path

import pytest

import backend.api.algo.agent_engine as facade

_ALGO = Path(facade.__file__).parent


def _public_defs(modname: str) -> list[str]:
    tree = ast.parse((_ALGO / f"{modname}.py").read_text())
    out: list[str] = []
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append(n.name)
        elif isinstance(n, ast.Assign):
            out += [t.id for t in n.targets if isinstance(t, ast.Name)]
    return [x for x in out if x != "logger"]


@pytest.mark.parametrize(
    "modname", ["agent_engine_pnl_history", "agent_engine_rich_alert"]
)
def test_facade_reexports_same_objects(modname):
    mod = importlib.import_module(f"backend.api.algo.{modname}")
    names = _public_defs(modname)
    assert names
    for n in names:
        assert getattr(facade, n) is getattr(mod, n), n


def test_known_names_resolve_from_facade():
    for n in ("_update_pnl_history", "_publish_live_theo_daily_loss",
              "get_live_theoretical_daily_loss", "_LIVE_THEO_DAILY_LOSS_CACHE",
              "_v2_format_threshold", "_v2_match_to_alertrow",
              "_ae_group_alert_rows", "_v2_expiry_risk_alert_enrichment"):
        assert hasattr(facade, n)


def test_moved_modules_share_the_facade_logger():
    for modname in ("agent_engine_pnl_history", "agent_engine_rich_alert"):
        mod = importlib.import_module(f"backend.api.algo.{modname}")
        assert mod.logger is facade.logger
