"""Request/response msgspec Structs split out of options.py (pure no-behaviour extraction; options re-exports every name)."""

import msgspec


class OptionGreeks(msgspec.Struct):
    delta: float
    gamma: float
    theta: float        # per day
    vega:  float        # per 1 % IV
    rho:   float        # per 1 % rate


class OptionRisk(msgspec.Struct):
    max_profit: float | None      # None = unlimited
    max_loss:   float | None
    breakeven:  float
    pop:        float             # 0..1
    long_short: str               # 'long' / 'short' / 'flat'
    # Expected value of the position at expiry (₹), integrated against
    # the lognormal pdf of the underlying using the calibrated σ. POP
    # tells you "how often you win"; EV tells you "weighted by win/loss
    # magnitudes, what the trade is worth on average".
    ev:           float
    # ev / |entry_cost| as a percentage — return-on-cost. Null when
    # entry_cost is zero (operator hasn't taken the trade yet).
    ev_pct:       float | None
    # Risk:reward = max_profit / |max_loss|. None for unbounded legs
    # (long calls, short puts) where the ratio isn't meaningful.
    rr_ratio:     float | None


class PayoffPoint(msgspec.Struct):
    spot:         float
    today_value:  float
    expiry_value: float


class IntermediateCurve(msgspec.Struct):
    """One time-slice curve between Today (full DTE) and Expiry (T=0).
    `values` is parallel-indexed against the same spot grid as `payoff`,
    so the frontend pairs `intermediate_curves[k].values[i]` with
    `payoff[i].spot`. `label` is a compact display string ("T-3d", "T-12h")
    suitable for the chart legend."""
    label:       str
    elapsed_pct: float       # 0..1 fraction of remaining time elapsed
    days_left:   float       # decimal days remaining at this slice
    values:      list[float]


class SpotResponse(msgspec.Struct):
    """Lightweight spot lookup — used by the chain picker to anchor
    its ATM highlight + auto-scroll on whichever underlying the
    operator picked, regardless of whether it matches the page's
    primary strategy underlying."""
    underlying:            str
    spot:                  float
    spot_source:           str            # 'sim' | 'live' | 'close' | 'depth' | 'futures' | 'fallback'
    spot_prev_close:       float | None
    spot_anchor_contract:  str | None = None  # e.g. CRUDEOIL25JUNFUT when source='futures'


class ChainQuoteRow(msgspec.Struct):
    """One strike's CE + PE top-of-book bid / ask. Any side may be null
    when the broker quote came back empty for that contract or the
    depth book was uncovered. depth_available flags indicate whether the
    bid/ask came from real market depth (True) or fell back to last_price (False)."""
    k:                  float
    ce_bid:             float | None
    ce_ask:             float | None
    pe_bid:             float | None
    pe_ask:             float | None
    ce_sym:             str | None = None
    pe_sym:             str | None = None
    ce_ls:              int | None = None
    pe_ls:              int | None = None
    exchange:           str | None = None
    ce_depth_available: bool = False
    pe_depth_available: bool = False
    # Last traded price per side (None when unknown). Closed market: the chain
    # shows this instead of bid/ask (issue #24) - a closed book's depth is stale.
    ce_ltp:             float | None = None
    pe_ltp:             float | None = None


class ChainQuotesResponse(msgspec.Struct):
    """Per-strike CE / PE bid / ask map for the chain picker — one
    round-trip populates the inline quote cells next to every Buy /
    Sell / (i) button on both sides of the strike grid.
    When expiry is omitted only the expiries list is returned (no broker call).

    stale=True means the data is from the off-market closed cache (or a
    cold-cache miss when the market is closed). The frontend should surface
    an appropriate indicator rather than showing an empty grid silently.
    message carries a human-readable explanation when stale=True."""
    underlying: str
    expiry:     str
    rows:       list[ChainQuoteRow]
    expiries:   list[str] = []
    stale:      bool = False
    message:    str = ""


class ChainSnapshotLeg(msgspec.Struct):
    """One side (CE or PE) of one strike — LTP + IV + per-share Greeks.
    All fields nullable so the LLM can see exactly what data was
    available and what was missing (rather than getting silent zeros)."""
    ltp:    float | None
    bid:    float | None
    ask:    float | None
    iv:     float | None          # calibrated implied vol (decimal, e.g. 0.18 = 18%)
    delta:  float | None
    gamma:  float | None
    theta:  float | None          # per-day
    vega:   float | None          # per 1% IV change
    rho:    float | None          # per 1% rate change


class ChainSnapshotRow(msgspec.Struct):
    """One strike with both sides + an `atm_distance` (signed:
    negative for strikes below spot, positive for above)."""
    k:            float
    atm_distance: float
    ce:           ChainSnapshotLeg
    pe:           ChainSnapshotLeg


class ChainSnapshotResponse(msgspec.Struct):
    """One-round-trip option chain with Greeks. Designed for the MCP
    get_options_chain_snapshot tool — saves the LLM from making
    `atm_window * 2 + 1` per-strike get_option_analytics calls when
    planning a multi-leg structure."""
    underlying:       str
    expiry:           str
    spot:             float
    spot_source:      str
    spot_prev_close:  float | None
    days_to_expiry:   float
    risk_free_rate:   float            # used to compute IV / Greeks
    atm_strike:       float | None     # nearest strike to spot
    rows:             list[ChainSnapshotRow]


class OptionAnalyticsResponse(msgspec.Struct):
    # Identification
    mode:          str
    symbol:        str
    underlying:    str
    opt_type:      str            # CE / PE
    strike:        float
    expiry:        str            # ISO date
    days_to_expiry: float

    # Position
    account:       str | None
    qty:           int
    avg_cost:      float          # entry premium per share

    # Pricing block
    spot:          float
    ltp:           float
    iv:            float
    theoretical:   float          # BS at current spot/IV/DTE
    discrepancy:   float          # ltp - theoretical
    discrepancy_pct: float        # %

    # Greeks (per share + position-scaled)
    greeks_per_share: OptionGreeks
    greeks_position:  OptionGreeks

    # Risk + payoff curve
    risk:                OptionRisk
    payoff:              list[PayoffPoint]
    # Intermediate-DTE Black-Scholes curves between Today and Expiry
    # — empty when caller passes time_slices=0 (default). Each entry's
    # `values` is parallel to `payoff` (same spot grid). NO default —
    # msgspec.Struct rejects required fields after optional ones, and
    # the route handler always supplies this list explicitly.
    intermediate_curves: list[IntermediateCurve]

    # Provenance — lets the UI flag stale data with a yellow chip.
    # ltp_source ∈ {'override','sim','live','cached','close','depth','avg_cost'} ('cached' = last good quote served after a live timeout)
    # spot_source ∈ {'override','sim','live','close','depth'}
    # iv_source  ∈ {'override','calibrated','default'}
    ltp_source:   str
    spot_source:  str
    iv_source:    str

    # Payoff x-axis range used. `span_pct` is the actual decimal fraction
    # applied (e.g. 0.06 = ±6 %); `span_sigmas` is the σ-multiple it was
    # derived from (e.g. 2.5 means the chart spans ±2.5σ at expiry). UI
    # shows the σ form in the chart footnote.
    span_pct:     float
    span_sigmas:  float

    # Yesterday's close on the underlying — lets the UI color the SPOT
    # value green/red depending on whether it's traded above or below
    # the prior close. Null when the broker didn't supply ohlc.close
    # (operator override, sim, fallback path).
    spot_prev_close: float | None = None

    # When source='futures' on an MCX commodity, the bare tradingsymbol
    # of the futures contract used as the spot anchor (e.g.
    # 'CRUDEOIL26SEPFUT'). None for index/equity paths and non-futures
    # sources. Lets the UI chip-tip show "Anchored on CRUDEOIL26SEPFUT"
    # so the operator knows which contract the IV was calibrated against.
    spot_anchor_contract: str | None = None


class HistoricalBar(msgspec.Struct):
    ts:     str
    open:   float
    high:   float
    low:    float
    close:  float
    volume: int


class HistoricalResponse(msgspec.Struct):
    symbol:           str
    instrument_token: int | None
    interval:         str
    bars:             list[HistoricalBar]
    # partial=True signals "empty result is likely transient — instruments
    # cache cold, broker rate-limited, or token resolution missed". The
    # frontend treats partial-empty as "keep loading state up + retry soon"
    # instead of immediately rendering "No data available." Operator-caught
    # BEL race: cold first call could return bars=[] with the broker still
    # warming, and the second call (after instruments map populated) had
    # data — the UI was flashing "No data available" between the two.
    partial:          bool = False


# Multi-leg strategy schemas. Each leg can come from any source — live
# broker, simulator, or operator imagination. The route resolves missing
# LTPs by hitting the broker; sim legs supply ltp inline so no broker
# round-trip is needed for them.
class StrategyLeg(msgspec.Struct):
    symbol:    str
    qty:       int                       # signed: + long, − short
    avg_cost:  float | None = None       # per-share entry premium; defaults to ltp
    ltp:       float | None = None       # current premium; fetched from broker if absent
    iv:        float | None = None       # IV override; calibrated from ltp otherwise
    # Caller's positions-row LTP for a real broker leg. NOT an override:
    # used only when the broker quote / closed-hours snapshot has no price,
    # ahead of the avg_cost (entry premium) fallback; ltp_source='position'.
    fallback_ltp: float | None = None
    # ISO-date expiry override (YYYY-MM-DD). The backend symbol parser
    # assumes NSE F&O's last-Thursday-of-month rule — fine for NIFTY,
    # BANKNIFTY, RELIANCE, etc., but wrong for MCX commodities (GOLDM
    # expires on the 5th day of the contract month, not the last
    # Thursday). The frontend already has the authoritative expiry in
    # its instruments cache (Kite's own `expiry` field per contract);
    # passing it here lets the backend skip the symbol-parser inference
    # for that leg.
    expiry:    str | None   = None


class StrategyRequest(msgspec.Struct):
    legs:        list[StrategyLeg]
    spot:        float | None = None     # spot override; sim or broker otherwise
    # span_pct=None auto-derives the chart range from σ × √T (using the
    # qty-weighted IV proxy across legs and the shared expiry). Pass an
    # explicit value to override. Clamped to [1%, 50%].
    span_pct:    float | None = None
    # σ-multiple used when span_pct is None. Default 3.0 → tick labels
    # at ±0.5σ, ±1σ, ±1.5σ, ±2σ, ±2.5σ, ±3σ on each side; covers
    # ~99.7 % of the lognormal mass at expiry.
    span_sigmas: float = 3.0
    points:      int   = 51
    # Number of intermediate-DTE Black-Scholes curves to draw between
    # the Today and Expiry lines. Default 0 keeps the response compact;
    # the /admin/options page passes 2 for two-slice (T-33%, T-67%)
    # rendering. Capped at 5.
    time_slices: int   = 0
    # What-if days-to-expiry reprice (Payoff-chart slider). None (the
    # default — every other caller) is a complete no-op: `today_value`
    # is computed exactly as before. A non-null value replaces
    # `today_value` with a reprice as if only `as_of_days` days remain
    # to the basket's own near-leg expiry — reusing the SAME
    # `_accumulate_leg_slice()` elapsed-fraction machinery that already
    # powers `intermediate_curves`. At `as_of_days=0` every leg collapses
    # to intrinsic value, matching `expiry_value` exactly for a single-
    # expiry basket. See `_strategy_resolve_as_of_elapsed()`.
    as_of_days:  float | None = None


class LegDetail(msgspec.Struct):
    symbol:       str
    opt_type:     str
    strike:       float
    qty:          int
    avg_cost:     float
    ltp:          float
    iv:           float
    theoretical:  float
    discrepancy:  float
    greeks:       OptionGreeks
    # Provenance per leg — UI flags any leg whose LTP came from a fallback
    # (close / avg_cost) so the operator knows which numbers to trust.
    ltp_source:   str = "live"
    iv_source:    str = "calibrated"


class StrategyRisk(msgspec.Struct):
    max_profit:  float                   # numerical max — only as wide as the curve
    max_loss:    float
    breakevens:  list[float]
    pop:         float                   # 0..1
    # EV: probability-weighted expiry value (lognormal pdf over the
    # curve's spot grid). For credit strategies this is typically slightly
    # positive; for paid-premium debit strategies it depends on whether
    # the breakevens sit inside or outside the lognormal mass.
    ev:          float
    ev_pct:      float | None            # ev / |net_cost| — null when net_cost == 0
    rr_ratio:    float | None            # max_profit / |max_loss| — null when unbounded


class StrategyResponse(msgspec.Struct):
    underlying:        str
    expiry:            str
    days_to_expiry:    float
    spot:              float
    net_cost:          float             # signed: + paid, − collected
    net_qty:           int               # ∑ signed qty (just for the header)
    iv_proxy:          float             # qty-weighted IV used by POP
    aggregate_greeks:    OptionGreeks
    risk:                StrategyRisk
    payoff:              list[PayoffPoint]
    intermediate_curves: list[IntermediateCurve]
    legs:                list[LegDetail]
    # Yesterday's close on the underlying — used by the UI to color
    # the SPOT value green/red depending on the day's direction. Null
    # when the broker didn't supply ohlc.close on the resolving leg.
    spot_prev_close:   float | None = None
    # Same provenance as single-leg /analytics — UI shows ±2.5σ in the
    # chart footnote when span_sigmas is non-zero.
    span_pct:          float = 0.10
    span_sigmas:       float = 0.0
    # True when the basket spans two or more distinct option expiry dates
    # (calendar spread / diagonal). Lets the frontend show a footnote that
    # the X-axis uses front-month as the spot reference, not the per-leg month.
    multi_expiry:      bool  = False
    # Resolved futures tradingsymbol used as the spot anchor when
    # source='futures' (MCX commodities). Null for index/equity paths.
    spot_anchor_contract: str | None = None
    # Provenance of the resolved spot — matches the single-leg
    # /analytics response. Lets the UI distinguish a real broker
    # reading ('live' / 'close' / 'depth' / 'futures' / 'cached') from
    # a synthetic fallback ('fallback' = median-strike anchor) and
    # suppress the spot marker entirely on the chart when the value
    # would be misleading. Earlier responses omitted this field, so
    # the frontend's `strategy.spot_source === 'fallback'` check at
    # the OptionsPayoff callsite was always false — a stale 8129
    # median-strike or stale-cached value would still display as a
    # real spot. Default 'live' so older clients that don't read the
    # field don't trip on a missing-default error.
    spot_source: str = 'live'
