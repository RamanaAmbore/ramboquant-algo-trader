"""Funds response schemas (split from schemas.py; re-exported there)."""
import msgspec


class FundsRow(msgspec.Struct):
    # cash/avail_margin/used_margin/collateral/live_cash/option_premium
    # are `float | None` per the missing-vs-zero convention (see
    # docs/reference/alerts.md "Alert evaluation and latching" and
    # backend/tests/broker/test_funds_missing_vs_zero.py): a broker
    # adapter (Dhan/Groww) surfaces `None` — not a coerced 0.0 — when
    # the underlying field is genuinely absent/unmapped, so only a
    # broker-confirmed real 0 renders as an actual zero downstream.
    # funds.py's _fetch() preserves that null through to this Struct
    # instead of blanket-filling every numeric column with 0.
    account: str
    cash: float | None           # avail opening_balance — start-of-day cash
    avail_margin: float | None   # net — what's left for trading after used_margin
    used_margin: float | None    # util debits
    collateral: float | None     # avail collateral
    # Defaults are 0 — older Kite responses without `avail.cash` /
    # `util.option_premium` (or any broker adapter that doesn't
    # surface them) fall through cleanly instead of raising a
    # missing-key construction error in the route's FundsRow(**r)
    # builder.
    live_cash:        float | None = 0.0  # avail cash (direct funds only, NOT avail.live_balance —
                                    # Kite's live_balance also includes collateral) — decreases
                                    # on option premium debit
    option_premium:   float | None = 0.0  # util option_premium — net cash spent on currently-held long options
                                   # (≈ debits − receipts; positive when net long premium)
    # Derived convenience columns — computed server-side so the frontend
    # never re-implements the arithmetic.
    available_funds:  float = 0.0  # = avail_margin — free cash for new trades (broker "net")
    available_cash:   float = 0.0  # = cash − option_premium — SOD cash net of locked option premiums
    # True when the row was substituted from broker_apis' per-account
    # last-known-good frame cache because the account's circuit breaker
    # was OPEN at fetch time. Frontend surfaces via slate row tint.
    account_stale: bool = False
    # HH:MM IST string of the last successful broker fetch for this
    # account. Non-empty only when account_stale=True.
    account_stale_since: str = ""
    # Derived once in the backend (#76 DRV-19); same formula as the frontend
    # fundsRowUtilPct / fundsRowUtilPctOrNull. util_pct is 0 when capacity is
    # empty, util_pct_or_null is None there; total_margin = used + avail.
    util_pct: float = 0.0
    util_pct_or_null: float | None = None
    total_margin: float = 0.0

    def __post_init__(self) -> None:
        from backend.api.helpers.funds_util import margin_capacity, util_pct, util_pct_or_null
        self.total_margin = margin_capacity(self.used_margin, self.avail_margin)
        self.util_pct = util_pct(self.used_margin, self.avail_margin)
        self.util_pct_or_null = util_pct_or_null(self.used_margin, self.avail_margin)


class FundsResponse(msgspec.Struct):
    rows: list[FundsRow]
    refreshed_at: str
    # Accounts whose rows were substituted from the broker_apis last-known-
    # good frame cache. See PositionsResponse.stale_accounts for details.
    stale_accounts: list[str] = []
    # Provenance of the payload. "empty-cross-session" = closed-hours, a
    # different trading session than the last close and no cached value, so
    # `rows` is empty by design (NOT "no funds"); frontends should show a
    # stale/unavailable state. "" = normal.
    source: str = ""
    stale: bool = False


# ---------------------------------------------------------------------------
