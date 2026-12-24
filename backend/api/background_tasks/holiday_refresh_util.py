"""Pure helpers for the 05:30 holiday refresh (GAP-36, #25)."""


def refresh_complete(outcomes: "dict | None") -> bool:
    """True only when every exchange refreshed successfully.

    A give-up after 08:00 (or a crash before ``outcomes`` was set) must not
    stamp the day's done-marker, so the next restart catch-up retries it.
    """
    return bool(outcomes) and all(ok for ok, _n in outcomes.values())
