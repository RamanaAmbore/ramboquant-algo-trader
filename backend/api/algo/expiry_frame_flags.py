"""Position frames the expiry scan read may be substitutes (#110 R9).

`broker_apis.fetch_positions()` returns a last-known-good or empty frame for
an account whose fetch failed, whose circuit breaker is open or whose
interval was skipped, and marks it in `df.attrs` (`stale`, `fetch_failed`,
`circuit_open`, `interval_skipped`). The expiry scan reads the rows and never
looked at the marks, so a scan built on an old or empty frame looked like a
fresh one. This reports it with an action-required alert naming the accounts.
The frames are the ones the scan itself read (no second fetch).
Staging still goes ahead on what was read: the release re-checks the live
position before any order is sent.
"""

from __future__ import annotations

from backend.api.algo.expiry_escalation import send_expiry_action_alert
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

FLAGS = ("stale", "fetch_failed", "circuit_open", "interval_skipped")


def account_states(dfs) -> list[tuple[str, list[str]]]:
    """(account, flags set; empty = fresh) of every account read. The zero-arg
    `fetch_positions()` returns ONE concatenated frame whose per-account marks
    live in `attrs["_per_account_signal"]` (an account holding nothing has no
    rows, only its entry there)."""
    out: list[tuple[str, list[str]]] = []
    for df in dfs or []:
        attrs = getattr(df, "attrs", None) or {}
        signal = attrs.get("_per_account_signal")
        for marks in signal if signal is not None else [attrs]:
            flags = [f for f in FLAGS if marks.get(f)]
            account = marks.get("account")
            if account or flags:
                out.append((str(account or "unknown account"), flags))
        if signal is None and not attrs.get("account") and "account" in getattr(df, "columns", ()):
            flags = [f for f in FLAGS if attrs.get(f)]
            out.extend((str(a), flags) for a in df["account"].unique())
    return out


def degraded_frames(dfs) -> list[tuple[str, list[str]]]:
    """(account, flags set) for every account that is not a fresh broker read."""
    return sorted((account, flags) for account, flags in account_states(dfs) if flags)


def report_degraded_position_frames(agent, engine, shim, exchanges, *, stage: str = "") -> list:
    """Alert when the frames this fire's scan read (`engine._position_frames`,
    kept by `ExpiryEngine._fetch_option_positions`) are flagged. Returns the
    degraded (account, flags) list. Never raises. `stage` keeps the alert
    episode of a caller apart: the early pre-close alert must not use up the
    close path's own alert of the day."""
    try:
        bad = degraded_frames(getattr(engine, "_position_frames", None))
        if not bad:
            return []
        from backend.shared.helpers.utils import mask_account
        names = ", ".join(sorted(exchanges or ()))
        body = (f"The expiry scan for {names} read position data that is not a fresh broker "
                f"read. Legs of these accounts may be missing or out of date. Check them and "
                f"close by hand if in the money:\n"
                + "\n".join(f"  {mask_account(a) if a != 'unknown account' else a}: "
                            f"{', '.join(flags)}" for a, flags in bad))
        logger.error(f"[EXPIRY-BLIND] degraded position frames: {body}")
        send_expiry_action_alert(
            "Expiry scan on stale position data: check by hand", body,
            episode=f"degraded_frames:{stage}{names}:" + ",".join(a for a, _ in bad),
            agent=agent, now=getattr(shim, "now", None))
        return bad
    except Exception as e:
        logger.error(f"[EXPIRY-BLIND] frame-flag check failed: {e}")
        return []
