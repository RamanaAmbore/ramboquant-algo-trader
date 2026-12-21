"""Dhan adapter split (2026-12-21): the facade re-exports the exact objects."""
from __future__ import annotations

import ast
import importlib
import pathlib

import pytest

_MODS = ("dhan_symbols", "dhan_normalizers", "dhan_ledger")
_ADAPTERS = pathlib.Path(__file__).resolve().parents[2] / "brokers" / "adapters"


def _public_defs(mod_name: str) -> list[str]:
    tree = ast.parse((_ADAPTERS / f"{mod_name}.py").read_text())
    out: list[str] = []
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
            out.append(n.name)
        elif isinstance(n, (ast.Assign, ast.AnnAssign)):
            tg = n.targets if isinstance(n, ast.Assign) else [n.target]
            out += [t.id for t in tg if isinstance(t, ast.Name)]
    return out


@pytest.mark.parametrize("mod_name", _MODS)
def test_facade_reexports_identical_objects(mod_name):
    facade = importlib.import_module("backend.brokers.adapters.dhan")
    mod = importlib.import_module(f"backend.brokers.adapters.{mod_name}")
    names = _public_defs(mod_name)
    assert names
    for name in names:
        assert getattr(facade, name) is getattr(mod, name), name


@pytest.mark.parametrize("mod_name", _MODS)
def test_new_modules_do_not_import_dhan(mod_name):
    tree = ast.parse((_ADAPTERS / f"{mod_name}.py").read_text())
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            assert n.module != "backend.brokers.adapters.dhan"
            if n.module == "backend.brokers.adapters":
                assert all(a.name != "dhan" for a in n.names)
        elif isinstance(n, ast.Import):
            assert all(a.name != "backend.brokers.adapters.dhan" for a in n.names)


def test_split_behaviour_spot_checks():
    facade = importlib.import_module("backend.brokers.adapters.dhan")
    assert facade._dhan_to_kite_symbol("CRUDEOIL-16JUL2026-8500-CE") == "CRUDEOIL26JUL8500CE"
    assert facade._dhan_exchange("NSE") == "NSE_EQ"
    assert facade._dhan_exchange_to_segment("MCX_COMM") == "commodity"
    assert facade._unwrap({"data": [1]}) == [1]
