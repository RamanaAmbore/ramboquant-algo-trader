"""Disk persistence for the last real in-session `FundsResponse`.

Why: funds has no DB snapshot source (unlike positions/holdings). The closed-hours
gate refuses a broker call across a trading-session boundary, so after any process
restart on a closed day the in-memory `funds` cache is cold, the NAV cash leg
resolves to 0.0 and firm NAV is UNDERSTATED (2026-12-19: 2.16 Cr shown as 1.35 Cr
after a deploy restart). Persisting the last good response lets the closed-hours
path freeze to it instead of to zero.

The file is written atomically (tmp + rename), mode 0600, only for a complete
response (rows present, no stale accounts, not an empty-cross-session placeholder).
A missing, corrupt or unreadable file is "no value", never an error.
"""
import os
from pathlib import Path
from typing import Optional

import msgspec

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_STATE_DIR = os.environ.get("RAMBOQ_STATE_DIR") or str(Path(__file__).resolve().parents[3] / ".log")
FUNDS_STATE_PATH = os.path.join(_STATE_DIR, "ramboq_funds_last_good.json")


def persist_funds(resp) -> bool:
    """Persist `resp` if it is a complete, real response. Returns True when written."""
    try:
        if resp is None or not resp.rows or resp.stale_accounts or resp.source or resp.stale:
            return False
        os.makedirs(os.path.dirname(FUNDS_STATE_PATH), exist_ok=True)
        tmp = FUNDS_STATE_PATH + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(msgspec.json.encode(resp))
        os.replace(tmp, FUNDS_STATE_PATH)
        return True
    except Exception as exc:  # persistence must never break a funds fetch
        logger.warning(f"funds persist failed: {type(exc).__name__}")
        return False


def persisting(resp):
    """Persist `resp` (when complete) and return it unchanged."""
    persist_funds(resp)
    return resp


def load_persisted_funds():
    """Return the last persisted `FundsResponse`, or None."""
    from backend.api.schemas import FundsResponse
    try:
        with open(FUNDS_STATE_PATH, "rb") as fh:
            return msgspec.json.decode(fh.read(), type=FundsResponse)
    except Exception:
        return None


def prime_funds_cache_from_disk() -> Optional[object]:
    """Seed the `funds` cache key with the persisted response as an ALREADY-EXPIRED
    entry (so `peek` stays None and `peek_stale` returns it — the closed-hours
    freeze convention). No-op when the key already holds any value. Returns the
    value now visible to `peek_stale`, or None."""
    from backend.api import cache
    existing = cache.peek_stale("funds")
    if existing is not None:
        return existing
    resp = load_persisted_funds()
    if resp is None:
        return None
    cache.put("funds", resp, ttl_seconds=0)
    return resp
