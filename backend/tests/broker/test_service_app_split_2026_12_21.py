"""Facade-split identity tests (service_app, 2026-12-21): every moved name is the SAME object on the facade and on its new module."""
import importlib

import pytest

FACADE = "backend.brokers.service.app"
MOVED = {'backend.brokers.service.app_lifecycle': ['_start_conn_event_queue', '_origin_hook', '_start_log_store', '_stop_log_store', '_stop_conn_event_queue', '_prewarm_force_stale_kite_token',  '_preload_db_lkg_on_startup', '_check_credential_drift_on_startup', '_watchdog_threshold', '_watchdog_cooldown_s', '_watchdog_slowed_interval_s']}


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
