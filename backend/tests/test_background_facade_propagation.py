"""Facade / split-module contract for ``backend.api.background``.

``background.py`` is a facade over ``backend/api/background_tasks/*``. Function
bodies resolve globals in their own module, so the facade routes attribute
writes (``mock.patch`` / ``monkeypatch``) into every module that holds the name
and routes rebindable state to its single owner. These tests pin that contract:

* every module global a body references actually exists in that module (no
  NameError lurking in a rarely-run branch after the move);
* a name held by several modules is the SAME object everywhere (so a write can
  be propagated without clobbering a different value);
* ``mock.patch("backend.api.background.X", ...)`` reaches every module holding
  X and is fully undone on exit -- the canary for "the patch silently stopped
  affecting the moved code";
* rebound state (``_DAILY_CONTENT_TASK``, ``_snapshot_fired_today`` ...) is read
  from / written to its owner only, never copied into the facade.
"""
from __future__ import annotations

import ast
import builtins
import symtable
import sys
from unittest import mock

import pytest

import backend.api.background as bg
from backend.tests.bg_source import TASKS_DIR

SUBMODULES = list(bg._SUBMODULES)
FACADE_ONLY_INFRA = {
    "sys", "types", "_SUBMODULES", "_STATE_OWNER", "_FacadeModule",
}


def _public_infra(name: str) -> bool:
    return name.startswith("__") or name.startswith("_bt_") or name in FACADE_ONLY_INFRA


def _module_globals_used(path) -> set[str]:
    src = path.read_text(encoding="utf-8")
    top = symtable.symtable(src, str(path), "exec")
    used: set[str] = set()

    def walk(t, is_top):
        for s in t.get_symbols():
            if is_top:
                if s.is_referenced() and not s.is_assigned() and not s.is_imported():
                    used.add(s.get_name())
            elif s.is_global() and s.is_referenced():
                used.add(s.get_name())
        for c in t.get_children():
            walk(c, False)

    walk(top, True)
    return used


@pytest.mark.parametrize("mod", SUBMODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_every_referenced_global_resolves_in_its_own_module(mod):
    path = TASKS_DIR / (mod.__name__.rsplit(".", 1)[-1] + ".py")
    missing = sorted(
        n for n in _module_globals_used(path)
        if n not in mod.__dict__ and not hasattr(builtins, n)
    )
    assert missing == [], f"{mod.__name__} references undefined globals: {missing}"


def test_modules_never_import_the_facade_at_module_level():
    for p in TASKS_DIR.glob("*.py"):
        for node in ast.parse(p.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.ImportFrom):
                assert node.module != "backend.api.background", p.name
            elif isinstance(node, ast.Import):
                assert all(a.name != "backend.api.background" for a in node.names), p.name


def _shared_names():
    names = set()
    for m in SUBMODULES:
        for n in m.__dict__:
            if n.startswith("__") or n in bg._STATE_OWNER:
                continue
            if n in bg.__dict__:
                names.add(n)
    return sorted(names)


def test_shared_names_are_the_same_object_everywhere():
    bad = []
    for n in _shared_names():
        holders = [m for m in SUBMODULES if n in m.__dict__]
        vals = {id(m.__dict__[n]) for m in holders} | {id(bg.__dict__[n])}
        if len(vals) != 1:
            bad.append((n, [m.__name__.rsplit(".", 1)[-1] for m in holders]))
    assert bad == []


def test_function_bodies_live_in_exactly_one_module():
    owner = {}
    dupes = []
    for m in SUBMODULES:
        for n, v in m.__dict__.items():
            if not n.startswith("__") and callable(v) and getattr(v, "__module__", None) == m.__name__ and hasattr(v, "__code__"):
                if n in owner:
                    dupes.append(n)
                owner[n] = m.__name__
    assert dupes == []
    # and the facade re-exports each of them as the identical function object
    for n, mod_name in owner.items():
        assert getattr(bg, n) is sys.modules[mod_name].__dict__[n], n


@pytest.mark.parametrize("name", _shared_names())
def test_patching_the_facade_reaches_every_module_holding_the_name(name):
    holders = [m for m in SUBMODULES if name in m.__dict__]
    originals = [m.__dict__[name] for m in holders]
    facade_original = bg.__dict__[name]
    sentinel = object()
    with mock.patch(f"backend.api.background.{name}", sentinel):
        assert bg.__dict__[name] is sentinel
        for m in holders:
            assert m.__dict__[name] is sentinel, f"{m.__name__} still sees the unpatched {name}"
    for m, orig in zip(holders, originals):
        assert m.__dict__[name] is orig, f"{m.__name__}.{name} not restored"
    assert bg.__dict__[name] is facade_original


def test_monkeypatch_setattr_and_plain_assignment_propagate(monkeypatch):
    marker = object()
    monkeypatch.setattr(bg, "timestamp_indian", marker)
    holders = [m for m in SUBMODULES if "timestamp_indian" in m.__dict__]
    assert holders, "expected at least one module to use timestamp_indian"
    assert all(m.__dict__["timestamp_indian"] is marker for m in holders)


STATE_NAMES = sorted(bg._STATE_OWNER)


def test_state_names_cover_every_global_statement_target():
    declared = set()
    for p in TASKS_DIR.glob("*.py"):
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Global):
                declared.update(node.names)
    assert declared == set(STATE_NAMES)


@pytest.mark.parametrize("name", STATE_NAMES)
def test_rebindable_state_is_owned_by_one_module_and_not_copied(name):
    owner = bg._STATE_OWNER[name]
    assert name not in bg.__dict__, "state must not be copied into the facade namespace"
    assert [m for m in SUBMODULES if name in m.__dict__] == [owner], \
        "rebindable state must live in exactly one module"
    assert getattr(bg, name) is owner.__dict__[name]
    original = owner.__dict__[name]
    sentinel = object()
    with mock.patch(f"backend.api.background.{name}", sentinel):
        assert owner.__dict__[name] is sentinel
        assert getattr(bg, name) is sentinel
        assert name not in bg.__dict__
    assert owner.__dict__[name] is original
    assert name not in bg.__dict__


def test_state_write_through_and_read_back_after_owner_rebinds():
    owner = bg._STATE_OWNER["_DAILY_CONTENT_TASK"]
    prev = owner._DAILY_CONTENT_TASK
    try:
        bg._DAILY_CONTENT_TASK = "A"
        assert owner._DAILY_CONTENT_TASK == "A"
        owner._DAILY_CONTENT_TASK = "B"          # the owner rebinds (as a spawner would)
        assert bg._DAILY_CONTENT_TASK == "B"     # the facade never goes stale
    finally:
        owner._DAILY_CONTENT_TASK = prev


@pytest.mark.asyncio
async def test_on_shutdown_cancels_the_owner_held_daily_content_task():
    import asyncio

    started = asyncio.Event()

    async def _forever():
        started.set()
        await asyncio.sleep(3600)

    task = asyncio.create_task(_forever())
    await started.wait()
    app = mock.MagicMock()
    app.state.bg_tasks = []
    with mock.patch("backend.api.background._DAILY_CONTENT_TASK", task), \
            mock.patch("backend.api.background._executor"):
        await bg.on_shutdown(app)
    assert task.cancelled()


def test_all_modules_share_the_original_logger_name():
    assert bg.logger.name == "backend.api.background"
    for m in SUBMODULES:
        if "logger" in m.__dict__:
            assert m.__dict__["logger"] is bg.logger


# ── Path(__file__) depth: the bodies moved one directory deeper ─────────────
def test_repo_root_expressions_resolve_to_the_repo_root():
    """`pnl_sync` / `perf_snapshot` derive the repo root from ``__file__`` inline
    and `ops_tasks._deploy_sync_repo_root` via ``parents[3]``; all three must land
    on the repo root after the move (venv, scripts/ and .log hang off it)."""
    from pathlib import Path

    from backend.api.background_tasks import ops_tasks, perf_snapshot, pnl_sync

    expected = Path(__file__).resolve().parents[2]
    assert (expected / "scripts" / "perf_baseline.py").exists()
    assert ops_tasks._deploy_sync_repo_root() == expected
    for mod in (pnl_sync, perf_snapshot):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "Path(__file__).resolve().parent.parent.parent.parent" in src
        assert Path(mod.__file__).resolve().parent.parent.parent.parent == expected
    # The facade-level alias still reaches the same function.
    assert bg._deploy_sync_repo_root() == expected


def test_dir_of_facade_lists_rebindable_state():
    listed = set(dir(bg))
    assert set(bg._STATE_OWNER) <= listed
