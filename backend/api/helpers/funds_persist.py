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

Session stamp (2026-12-20): the file is an envelope `{session_date, in_session,
captured_at, resp}`. `in_session` is True when any segment was open at capture.
A capture taken with every segment closed (the documented pre-open residual
window, where `funds_same_trading_session_as_now()` still allows a live call and
the broker returns weekend/pre-open-reset margins) NEVER overwrites a file whose
stamp is a real in-session capture — unless that file is already older than
`MAX_AGE_DAYS`. `prime_funds_cache_from_disk` refuses a file older than
`MAX_AGE_DAYS` (4 calendar days: covers Fri close -> Mon pre-open plus one
holiday) and logs once per process. A legacy un-enveloped file is aged by mtime.
"""
import os
import time
from pathlib import Path
from typing import Optional

import msgspec

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

MAX_AGE_DAYS = 4
_stale_logged = False


class _Stamp(msgspec.Struct):
    session_date: str
    in_session: bool
    captured_at: float


class _Env(_Stamp):
    resp: msgspec.Raw


def _read_env() -> Optional[_Env]:
    try:
        with open(FUNDS_STATE_PATH, "rb") as fh:
            return msgspec.json.decode(fh.read(), type=_Env)
    except Exception:
        return None  # missing, corrupt or legacy (un-enveloped) file


def _too_old(captured_at: float) -> bool:
    return (time.time() - captured_at) > MAX_AGE_DAYS * 86400


def _capture_stamp() -> "tuple[str, bool]":
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.api.helpers import exchange_clock
    from backend.shared.helpers.date_time_utils import timestamp_indian
    return (session_date_of(timestamp_indian()).isoformat(),
            bool(exchange_clock.is_any_segment_open()))

from backend.shared.helpers.state_paths import state_dir as _state_dir
_STATE_DIR = _state_dir(str(Path(__file__).resolve().parents[3] / ".log"))
FUNDS_STATE_PATH = os.path.join(_STATE_DIR, "ramboq_funds_last_good.json")


def persist_funds(resp) -> bool:
    """Persist `resp` if it is a complete, real response. Returns True when written."""
    try:
        if resp is None or not resp.rows or resp.stale_accounts or resp.source or resp.stale:
            return False
        session_date, in_session = _capture_stamp()
        prior = _read_env()
        if prior and prior.in_session and not in_session and not _too_old(prior.captured_at):
            logger.info("funds persist skipped: all-closed capture must not replace "
                        f"the in-session file (session {prior.session_date})")
            return False
        os.makedirs(os.path.dirname(FUNDS_STATE_PATH), exist_ok=True)
        tmp = FUNDS_STATE_PATH + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(msgspec.json.encode(_Env(
                session_date, in_session, time.time(),
                msgspec.Raw(msgspec.json.encode(resp)))))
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
        env = _read_env()
        if env is not None:
            return msgspec.json.decode(env.resp, type=FundsResponse)
        with open(FUNDS_STATE_PATH, "rb") as fh:  # legacy un-enveloped file
            return msgspec.json.decode(fh.read(), type=FundsResponse)
    except Exception:
        return None


def _persisted_age_ok() -> bool:
    """False (logged once per process) when the file is older than MAX_AGE_DAYS."""
    global _stale_logged
    try:
        env = _read_env()
        captured = env.captured_at if env is not None else os.stat(FUNDS_STATE_PATH).st_mtime
    except Exception:
        return True  # unreadable: load_persisted_funds() will say "no value"
    if not _too_old(captured):
        return True
    if not _stale_logged:
        _stale_logged = True
        logger.warning(f"persisted funds file older than {MAX_AGE_DAYS}d — not primed")
    return False


def prime_funds_cache_from_disk() -> Optional[object]:
    """Seed the `funds` cache key with the persisted response as an ALREADY-EXPIRED
    entry (so `peek` stays None and `peek_stale` returns it — the closed-hours
    freeze convention). No-op when the key already holds any value. Returns the
    value now visible to `peek_stale`, or None."""
    from backend.api import cache
    existing = cache.peek_stale("funds")
    if existing is not None:
        return existing
    resp = load_persisted_funds() if _persisted_age_ok() else None
    if resp is None:
        return None
    cache.put("funds", resp, ttl_seconds=0)
    return resp
