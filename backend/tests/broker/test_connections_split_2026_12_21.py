"""Facade-split identity tests (connections, 2026-12-21): every moved name is the SAME object on the facade and on its new module."""
import importlib

import pytest

FACADE = "backend.brokers.connections"
MOVED = {'backend.brokers.connections_ipv6': ['_IPV6_FAMILY_OVERRIDE', '_ramboq_allowed_gai_family', '_IPv6SourceAdapter'], 'backend.brokers.connections_helpers': ['_safe_lock_name', '_extract_http_error_message']}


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
