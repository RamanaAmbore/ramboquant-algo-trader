"""The autouse guards in conftest restore process-global state, so a test's
mutations never reach the next test. Tests run in file order: *_leaks then
*_is_clean pairs."""
from __future__ import annotations

import sys
from datetime import date

import backend.api.routes.options as options_mod
import backend.brokers.registry as registry_mod
import backend.shared.helpers.utils as utils_mod
from backend.api.background_tasks import session_cycle


def test_a_registry_starts_empty_then_leaks():
    assert utils_mod._REGISTRY == {}                  # reset at start of every test
    utils_mod.register_accounts(["DH1111", "DH2222"])
    assert utils_mod._REGISTRY


def test_b_registry_is_clean_again():
    assert utils_mod._REGISTRY == {}
    assert utils_mod.mask_account("DH3747") == "DH####"


def test_c_snapshot_sentinel_leaks():
    session_cycle._snapshot_fired_today.pop("MCX", None)
    session_cycle._snapshot_fired_today["NSE"] = date(2026, 1, 1)
    session_cycle._snapshot_fired_today = {"X": None}  # rebind too


def test_d_snapshot_sentinel_restored():
    assert set(session_cycle._snapshot_fired_today) >= {"NON-MCX", "MCX"}
    assert "NSE" not in session_cycle._snapshot_fired_today


def test_e_option_cache_and_ctx_leak():
    options_mod._LAST_KNOWN_SPOT["LEAK"] = (1.0, 2.0)
    registry_mod._MDB_CTX.set(object())


def test_f_option_cache_and_ctx_restored():
    assert "LEAK" not in options_mod._LAST_KNOWN_SPOT
    assert registry_mod._MDB_CTX.get(None) is None


def test_g_ssot_result_cache_leaks():
    from backend.api.routes import quote as q
    q._get_today_token_map._result_cache["leak-key"] = {("X", "NSE"): 1}


def test_h_ssot_result_cache_restored():
    from backend.api.routes import quote as q
    assert "leak-key" not in q._get_today_token_map._result_cache


def test_state_dir_is_private():
    assert sys.modules["backend.brokers.broker_apis"]._CB_STATE_PATH.startswith(
        __import__("os").environ["RAMBOQ_STATE_DIR"])
