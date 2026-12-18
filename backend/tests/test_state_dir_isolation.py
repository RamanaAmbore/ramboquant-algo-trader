"""Cross-process state files honour RAMBOQ_STATE_DIR (default /tmp) and the
suite is pointed at a private dir, so a test run never reads or writes the
real /tmp/ramboq_*.json files used by live services and other runs."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

CONSTANTS = [
    ("backend.brokers.broker_apis", "_CB_STATE_PATH", "ramboq_cb_state.json"),
    ("backend.brokers.broker_apis", "_COOLOFF_PATH", "ramboq_dhan_cooloff.json"),
    ("backend.brokers.connections", "_KITE_LOGIN_COOLOFF_PATH", "ramboq_kite_login_cooloff.json"),
    ("backend.brokers.connections", "_DHAN_LOGIN_COOLOFF_PATH", "ramboq_dhan_login_cooloff.json"),
    ("backend.brokers.kite_ticker", "_FAILOVER_COOLOFF_PATH", "ramboq_kite_failover_cooloff.json"),
]


def test_suite_runs_with_a_private_state_dir():
    d = os.environ["RAMBOQ_STATE_DIR"]
    assert d != "/tmp" and os.path.isdir(d)


@pytest.mark.parametrize("mod,attr,fname", CONSTANTS)
def test_state_paths_live_under_the_state_dir_in_this_process(mod, attr, fname):
    import importlib
    path = getattr(importlib.import_module(mod), attr)
    # tests/broker/conftest.py re-points the login cool-offs per test; those
    # are still never the real /tmp files
    assert path != os.path.join("/tmp", fname)


@pytest.mark.parametrize("mod,attr,fname", CONSTANTS)
def test_default_without_env_is_the_tmp_path_and_env_overrides(mod, attr, fname):
    code = f"import {mod} as m; print(m.{attr})"
    base = {k: v for k, v in os.environ.items() if k != "RAMBOQ_STATE_DIR"}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=base, cwd=os.getcwd()).stdout.strip().splitlines()[-1]
    assert out == os.path.join("/tmp", fname)
    out2 = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={**base, "RAMBOQ_STATE_DIR": "/var/tmp/x"},
                          cwd=os.getcwd()).stdout.strip().splitlines()[-1]
    assert out2 == os.path.join("/var/tmp/x", fname)
