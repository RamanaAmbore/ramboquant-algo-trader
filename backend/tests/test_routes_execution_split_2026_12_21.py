"""Facade identity for the routes/execution.py split (no behaviour change)."""
import ast
import importlib
import inspect
import subprocess
import sys

import pytest

facade = importlib.import_module("backend.api.routes.execution")

_MODULES = {
    "execution_schemas": [
        "ExecutionModeRequest",
        "ExecutionModeResponse",
        "ModeSessionInfo",
        "ModeSessionListResponse",
        "SessionInfo",
        "SessionReplayRequest",
    ],
    "execution_helpers": [
        "BOOT_ID",
        "ModeSessionConflict",
        "_FORCE_ROLES",
        "_RS_RESERVED_KEYS",
        "_SESSION_KEY",
        "_can_force",
        "_can_toggle_live_lock",
        "_list_sessions_counts",
        "_list_sessions_rows",
        "_rs_fetch_row",
        "_rs_start_replay",
        "_rs_start_sim",
        "_session_dict",
        "_sm_require_live_lock_role",
        "_sm_resolve_identity",
    ],
}

_CASES = [(m, n) for m, names in _MODULES.items() for n in names]


@pytest.mark.parametrize("mod,name", _CASES)
def test_facade_reexports_same_object(mod, name):
    new = importlib.import_module(f"backend.api.routes.{mod}")
    assert getattr(facade, name) is getattr(new, name)


@pytest.mark.parametrize("mod", list(_MODULES))
def test_new_module_does_not_import_facade(mod):
    new = importlib.import_module(f"backend.api.routes.{mod}")
    tree = ast.parse(inspect.getsource(new))
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            assert (n.module or "").rsplit(".", 1)[-1] != "execution"
            assert not any(a.name == "execution" for a in n.names)


@pytest.mark.parametrize("mod", list(_MODULES))
def test_new_module_imports_in_fresh_interpreter(mod):
    r = subprocess.run([sys.executable, "-c", f"import backend.api.routes.{mod}"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
