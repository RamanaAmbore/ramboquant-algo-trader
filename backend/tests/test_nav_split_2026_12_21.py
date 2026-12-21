"""nav.py -> nav_frames.py / nav_phases.py facade split (no behaviour change)."""
import ast
import inspect

import backend.api.algo.nav as facade
import backend.api.algo.nav_frames as frames
import backend.api.algo.nav_phases as phases

# Patched by tests / stateful: must stay defined in the facade itself.
_STAY = {
    "compute_firm_nav", "write_nav_snapshot", "_resolve_conn_keys",
    "_resolve_inactive_db_accounts", "_fetch_pnl_coverage",
    "_fetch_realized_pnl_phase", "_fetch_holdings_from_snapshot",
    "_fetch_funds_phase", "_fetch_holdings_phase",
    "_resolve_broker_kind_for_account", "_broker_kind_from_id",
}


def _public(m) -> list[str]:
    out = []
    for n in ast.parse(inspect.getsource(m)).body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(n.name)
        elif isinstance(n, ast.Assign):
            out += [t.id for t in n.targets if isinstance(t, ast.Name) and t.id != "logger"]
    return out


def test_moved_names_are_same_objects():
    for m, minimum in ((frames, 15), (phases, 9)):
        names = _public(m)
        assert len(names) >= minimum
        for n in names:
            assert getattr(facade, n) is getattr(m, n), n


def test_patch_targets_and_state_stay_in_facade():
    for n in _STAY:
        assert getattr(facade, n).__module__ == "backend.api.algo.nav", n
        assert not hasattr(frames, n) and not hasattr(phases, n), n
    assert isinstance(facade._DB_BROKER_IDS, dict)
    assert not hasattr(frames, "_DB_BROKER_IDS")


def test_no_facade_import_and_same_logger():
    for m in (frames, phases):
        src = inspect.getsource(m)
        assert "from backend.api.algo.nav import" not in src
        assert m.logger is facade.logger
