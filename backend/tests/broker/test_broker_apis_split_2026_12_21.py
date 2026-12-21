"""Facade-split identity tests (broker_apis, 2026-12-21): every moved name is the SAME object on the facade and on its new module."""
import importlib

import pytest

FACADE = "backend.brokers.broker_apis"
MOVED = {'backend.brokers.broker_apis_backfill': ['_bmd_build_key_index', '_bmd_is_missing_val', '_bmd_recompute_derived', '_is_dead_raw_quote', '_bmd_mark_stale_column'], 'backend.brokers.broker_apis_sessions': [ 'merge_kite_cooloff_state']}


@pytest.mark.parametrize("modname,names", sorted(MOVED.items()))
def test_moved_names_are_identical_on_facade(modname, names):
    facade = importlib.import_module(FACADE)
    mod = importlib.import_module(modname)
    for name in names:
        assert getattr(facade, name) is getattr(mod, name), name


@pytest.mark.parametrize("modname", sorted(MOVED))
def test_new_module_does_not_import_facade(modname):
    mod = importlib.import_module(modname)
    src = open(mod.__file__).read()
    assert f"from {FACADE} import" not in src and f"import {FACADE}" not in src
