"""Atomic, lock-guarded persistence for the broker login cool-off file (GAP-37, #25).

The Kite cool-off file used to be a bare read-modify-write (`open(path, "w")`)
with no lock and no atomic replace, so two processes (prod and dev share the
file) could lose an update or a crash could leave a half-written file, and the
failure streak lived only in memory so a restart restarted escalation from the
first tier. The file maps `account -> blocked_until epoch` (the original format,
still read and written) plus an additive `"<account>#streak" -> int`.

`update()` holds an exclusive flock on a sibling `.lock` file for the whole
read-merge-write and replaces the file with `os.replace`.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
from typing import Optional

_LOCK_TIMEOUT_S = 10.0
_LOCK_POLL_S = 0.05
STREAK_SUFFIX = "#streak"


def _load(path: str) -> dict:
    try:
        with open(path) as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def read(path: str, account: str) -> "tuple[float, int]":
    """(blocked_until epoch, failure streak) for `account`; (0.0, 0) when absent
    or unreadable. Accepts the legacy file with no streak keys."""
    data = _load(path)
    try:
        blocked = float(data.get(account, 0.0) or 0.0)
    except (TypeError, ValueError):
        blocked = 0.0
    try:
        streak = int(data.get(account + STREAK_SUFFIX, 0) or 0)
    except (TypeError, ValueError):
        streak = 0
    return blocked, streak


@contextlib.contextmanager
def _locked(path: str):
    from backend.brokers.adapters._adapter_common import flock_poll
    fp = open(path + ".lock", "a+")
    try:
        flock_poll(
            fp, fcntl.LOCK_EX, timeout_s=_LOCK_TIMEOUT_S, poll_s=_LOCK_POLL_S,
            timeout_exc=lambda: TimeoutError(f"cool-off file lock timeout: {path}"),
        )
        yield
    finally:
        with contextlib.suppress(Exception):
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        fp.close()


def update(path: str, account: str, blocked_until: Optional[float], streak: int = 0) -> None:
    """Set `account`'s block + streak, or clear both when `blocked_until` is None.
    Other accounts' entries are preserved (read-merge-write under the lock)."""
    with _locked(path):
        data = _load(path)
        if blocked_until is None:
            data.pop(account, None)
            data.pop(account + STREAK_SUFFIX, None)
        else:
            data[account] = blocked_until
            data[account + STREAK_SUFFIX] = int(streak)
        tmp = f"{path}.tmp.{os.getpid()}"
        with open(tmp, "w") as fp:
            json.dump(data, fp)
        os.replace(tmp, path)


def write_json_atomic(path: str, data: dict) -> None:
    """Write `data` as JSON via tmp + os.replace so a crash or concurrent reader
    never sees a half-written file (GAP-16)."""
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w") as fp:
        json.dump(data, fp)
    os.replace(tmp, path)
