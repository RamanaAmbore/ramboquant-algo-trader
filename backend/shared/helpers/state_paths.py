"""Single source for the cross-process state directory and the conn-service
socket path (#106).

`RAMBOQ_STATE_DIR` overrides the state directory. The default stays `/tmp`
for the broker layer, whose cool-off and circuit-breaker files are shared
with the conn service. The API-side funds cache passes its own default
(the repo `.log/`) explicitly, so the one difference is stated in one place
and not re-spelled per module.

`RAMBOQ_CONN_SOCK` overrides the conn-service UDS path; the default matches
the systemd unit (`--uds`).
"""
from __future__ import annotations

import os

DEFAULT_STATE_DIR = "/tmp"
DEFAULT_CONN_SOCK = "/tmp/ramboq_conn.sock"


def state_dir(default: str = DEFAULT_STATE_DIR) -> str:
    """Directory for cross-process state files (env wins, else `default`)."""
    return os.environ.get("RAMBOQ_STATE_DIR") or default


def conn_sock() -> str:
    """Path of the conn-service Unix domain socket."""
    return os.environ.get("RAMBOQ_CONN_SOCK") or DEFAULT_CONN_SOCK
