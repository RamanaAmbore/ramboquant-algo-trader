"""`is_expiry_close_active` (#127): the wide gate of the single expiry close agent.

1.0 when at least one exchange (MCX or NFO) is open and an open F&O position
on it expires exactly today; else 0.0. Never None. It does not look at the
cycle timing: each `expiry_close_cycle` call decides from its own `start`
whether it is inside its cycle, so a WHEN condition never needs the DO
call's parameters. Reuses the per-exchange expiry-today and minutes-to-close
resolvers of the pre-close window metrics (an exchange with no countdown,
i.e. closed, never matches).
"""

from __future__ import annotations

from backend.api.algo.grammar_tokens.metric_is_expiry_preclose_alert_window import (
    _expiry_preclose_exchanges,
)

_WHOLE_SESSION_MINUTES = 24 * 60.0


def expiry_close_exchanges(ctx, row=None) -> set[str]:
    """Exchanges that are open now with a held position expiring today."""
    return _expiry_preclose_exchanges(ctx, row, _WHOLE_SESSION_MINUTES)


def _metric_is_expiry_close_active(ctx, row):
    return 1.0 if expiry_close_exchanges(ctx, row) else 0.0
