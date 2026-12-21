"""Kite cooloff snapshot merge.

Moved verbatim out of broker_apis.py (facade split, no behaviour change).
"""



def merge_kite_cooloff_state(snapshot: dict[str, dict]) -> dict[str, dict]:
    """Merge each Kite account's live login-cooloff state
    (`is_cooling_off: bool`, `blocked_until: float | None`) onto
    `snapshot`'s per-account dicts, in place, and return it.

    F1(b) (2026-11-20 incident). Shared by both `fetch_health_snapshot()`
    branches below AND `backend/brokers/service/routes.py`'s
    `/health/brokers` endpoint, so the merge happens exactly once, the
    same way, regardless of whether the caller is running local
    (RAMBOQ_USE_CONN_SERVICE unset, `Connections()` is the real
    in-process registry here) or is conn_service itself serving that
    endpoint (`Connections()` is also real there — it's the SAME
    process that owns every broker session). The one case this does
    NOT cover is the cutover HTTP round-trip in `fetch_health_snapshot()`
    below: there, `Connections()` in THIS process holds only
    `RemoteBroker` stubs with no real `KiteConnection`/`is_login_cooling_
    off`, so this merge would be a no-op here regardless — the conn_service
    ROUTE already did the real merge before the fields crossed the UDS.

    Dhan/Groww connections have no `is_login_cooling_off` method, so
    `getattr(..., None)` + `callable()` naturally scopes this to Kite
    accounts only — both fields are left absent (not set to a default)
    for every other account, matching the route's own documented
    behaviour.
    """
    from backend.brokers.connections import Connections

    for account, conn_obj in list(Connections().conn.items()):
        cooloff_fn = getattr(conn_obj, "is_login_cooling_off", None)
        if not callable(cooloff_fn):
            continue
        try:
            # `is True`, not bare truthiness — see the matching comment
            # in `registry.py`'s F7 check for why (MagicMock
            # auto-vivification hazard).
            is_cooling_off = cooloff_fn() is True
        except Exception:
            is_cooling_off = False
        blocked_until: float | None = None
        if is_cooling_off:
            blocked_fn = getattr(conn_obj, "cooloff_blocked_until", None)
            if callable(blocked_fn):
                try:
                    blocked_until = float(blocked_fn())
                except Exception:
                    blocked_until = None
        entry = snapshot.setdefault(account, {})
        entry["is_cooling_off"] = is_cooling_off
        entry["blocked_until"] = blocked_until
    return snapshot
