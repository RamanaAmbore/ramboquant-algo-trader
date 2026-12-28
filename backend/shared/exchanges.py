"""Canonical exchange registry — single source of truth for exchange code,
market segment, and F&O/commodity classification.

2026-12-09, Sprint 0+1 of `docs/audits/BACKLOG_COUNTRY_CODE_EXCHANGE.md` — before
this module, the same information was hand-duplicated across five independent
tuples/sets, two of which had already drifted apart from reality:

  - `backend/api/routes/orders_helpers.py:_EXCHANGES` (8 exchanges, correct)
  - `backend/api/routes/instruments.py:_EXCHANGES` (ONLY 5 — confirmed STALE
    DRIFT, not an intentional restriction: no comment/docstring/test anywhere
    marked it deliberate, the function's own docstring says "across all
    relevant exchanges" implying comprehensiveness, and the list was simply
    never touched when BFO/NCO/BCD were added elsewhere)
  - `backend/api/algo/actions_preflight.py:_FO_EXCHANGES` (omitted `BCD` —
    confirmed STALE DRIFT and a REAL, LIVE safety gap:
    `_preflight_validate_lots()`'s own docstring says its G1/G2 lot-multiple
    and fat-finger-cap checks apply "uniformly to every F&O exchange," but a
    BCD order skipped them because of this one omission)
  - `backend/api/routes/orders_place.py:_FO_EXCHANGES` (6 exchanges, correct
    — included `BCD`)
  - `backend/brokers/base.py:_MCX_EXCHANGES` (2 exchanges, correct)

`FO_EXCHANGES` below is the UNION of the two pre-existing `_FO_EXCHANGES`
tuples (`{NFO, MCX, NCO, CDS, BFO, BCD}`) — six exchanges, a STRICT SUBSET of
`ALL_EXCHANGES`. It does NOT include NSE/BSE (equity cash, not F&O). Do not
confuse "the registry's full 8-exchange set" with "the F&O subset" — they are
different views over the same eight rows.

Deliberately zero backend-internal imports (same "no broker imports, zero
dependencies" convention as `backend/shared/helpers/backoff.py`) — this module
is imported from `backend/brokers/base.py`, which is loaded inside
`ramboq_conn` as well as `ramboq_api`, so it must never pull in anything that
could create a circular import or a heavyweight dependency chain for either
process.

`segment`/`is_fo`/`is_commodity` were derived from the pre-existing, already-
correct sources of truth, never guessed: `segment` matches
`backend/api/algo/agent_engine.py:_EXCHANGE_TO_SEGMENT` exactly (and, by
extension, the `market_segments` equity/commodity exchange lists in
`backend/config/backend_config.yaml`); `is_fo` matches the confirmed union
above; `is_commodity` matches the pre-existing `base.py:_MCX_EXCHANGES`.

`country` (ISO-3166 alpha-2) and `currency` (ISO-4217) are two INDEPENDENT
per-exchange fields (Sprint 3 of the backlog). Currency is deliberately NOT
derived from country: GIFT City / India INX is country "IN" but trades in
USD. Every exchange registered today is "IN"/"INR".

Consumers (Sprint 1, this change): `orders_helpers.py`, `instruments.py`,
`orders_place.py`, `actions_preflight.py`, `base.py` — see
`scripts/generate_exchange_artifacts.py` for the frontend/grammar-YAML mirror
of this same data (Console's command grammar needs synchronous availability,
ruling out a runtime fetch of this module).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ExchangeSpec:
    """One row of the registry. `segment` is one of `"equity"` /
    `"commodity"` — the same two values `_EXCHANGE_TO_SEGMENT` already uses.
    `is_fo` is True for an exchange that trades futures/options (derivatives);
    `is_commodity` is True for an MCX-style exchange whose quantities are
    denominated in LOTS on the wire, per the exchange's own convention (see
    `base.py:_validate_exchange_qty_multiple`'s own docstring)."""

    code: str
    segment: str
    is_fo: bool
    is_commodity: bool
    country: str = "IN"
    currency: str = "INR"
    #: Quote-demotion class: exchanges sharing a class share tradingsymbols and a
    #: lower-priority (registry order) one must never overwrite a higher one in
    #: the frontend symbolStore. "" = never demoted (e.g. NSE/BSE).
    demotion_class: str = ""
    #: Order-hours group. "" = same as `segment`. CDS/BCD are "currency":
    #: their ORDER-HOURS gate (and /api/market/status `cds_open`) uses the
    #: 09:00-17:00 currency-derivatives session, while `segment` stays
    #: "equity" so the margin wallet / P&L bucket / pre-open pin mapping is
    #: unchanged (2026-12-16).
    hours_group: str = ""


# Canonical order: equity-segment exchanges first (cash, then each F&O
# variant), then commodity-segment exchanges. This is the order every
# derived view below preserves — `ALL_EXCHANGES`/`FO_EXCHANGES`/
# `COMMODITY_EXCHANGES` are plain tuples, not sets, specifically so a
# generated artifact (JSON / grammar YAML enum) is deterministic and
# reviewable in a diff, never re-ordered by hash on every regeneration.
_REGISTRY: tuple[ExchangeSpec, ...] = (
    ExchangeSpec(code="NSE", segment="equity", is_fo=False, is_commodity=False, country="IN", currency="INR"),
    ExchangeSpec(code="BSE", segment="equity", is_fo=False, is_commodity=False, country="IN", currency="INR"),
    ExchangeSpec(code="NFO", segment="equity", is_fo=True, is_commodity=False, country="IN", currency="INR", demotion_class="nfo_bfo", hours_group="derivatives"),
    ExchangeSpec(code="BFO", segment="equity", is_fo=True, is_commodity=False, country="IN", currency="INR", demotion_class="nfo_bfo", hours_group="derivatives"),
    ExchangeSpec(code="CDS", segment="equity", is_fo=True, is_commodity=False, country="IN", currency="INR", demotion_class="cds_bcd", hours_group="currency"),
    ExchangeSpec(code="BCD", segment="equity", is_fo=True, is_commodity=False, country="IN", currency="INR", demotion_class="cds_bcd", hours_group="currency"),
    ExchangeSpec(code="MCX", segment="commodity", is_fo=True, is_commodity=True, country="IN", currency="INR", demotion_class="commodity"),
    ExchangeSpec(code="NCO", segment="commodity", is_fo=True, is_commodity=True, country="IN", currency="INR", demotion_class="commodity"),
)

# code -> ExchangeSpec, for a caller that needs the full row (segment/is_fo/
# is_commodity together), not just a membership check.
EXCHANGES: dict[str, ExchangeSpec] = {spec.code: spec for spec in _REGISTRY}

#: All 8 registered exchange codes. Replaces `orders_helpers.py:_EXCHANGES`
#: (unchanged, 8 entries) and `instruments.py:_EXCHANGES` (widened from 5).
ALL_EXCHANGES: tuple[str, ...] = tuple(spec.code for spec in _REGISTRY)

#: The 6-exchange F&O subset — `{NFO, BFO, CDS, BCD, MCX, NCO}`. Replaces
#: `orders_place.py:_FO_EXCHANGES` (unchanged) and
#: `actions_preflight.py:_FO_EXCHANGES` (gains `BCD`, closing the safety gap
#: described in this module's own docstring above).
FO_EXCHANGES: tuple[str, ...] = tuple(spec.code for spec in _REGISTRY if spec.is_fo)

#: The 2-exchange commodity (lot-denominated) subset — `{MCX, NCO}`.
#: Replaces `base.py:_MCX_EXCHANGES`.
COMMODITY_EXCHANGES: tuple[str, ...] = tuple(
    spec.code for spec in _REGISTRY if spec.is_commodity
)


#: Currency-derivatives exchanges whose order-hours differ from equity
#: (NSE/BSE currency derivatives trade 09:00-17:00 IST) — `{CDS, BCD}`.
CURRENCY_HOURS_EXCHANGES: tuple[str, ...] = tuple(
    spec.code for spec in _REGISTRY if spec.hours_group == "currency"
)

#: Equity F&O: trades later than the cash session — `{NFO, BFO}` (#140).
DERIVATIVES_HOURS_EXCHANGES: tuple[str, ...] = tuple(
    spec.code for spec in _REGISTRY if spec.hours_group == "derivatives"
)


def hours_group_for_exchange(code: "str | None") -> "str | None":
    """Order-hours group ("equity" / "commodity" / "currency" / "derivatives") for an
    exchange code; None for unknown. Defaults to the exchange's segment."""
    if not code:
        return None
    spec = EXCHANGES.get(str(code).upper().strip())
    if spec is None:
        return None
    return spec.hours_group or spec.segment


def is_commodity_exchange(code: "str | None") -> bool:
    """True for a lot-denominated commodity exchange (MCX, NCO). Case-
    insensitive and None-safe; the single replacement for hand-written
    `("MCX", "NCO")` literals."""
    if not code:
        return False
    return str(code).upper().strip() in COMMODITY_EXCHANGES


#: Demotion classes in first-seen order, each a tuple of member codes in
#: registry (priority) order. Generated into exchanges.json.
DEMOTION_CLASSES: tuple[tuple[str, ...], ...] = tuple(
    tuple(s.code for s in _REGISTRY if s.demotion_class == c)
    for c in dict.fromkeys(s.demotion_class for s in _REGISTRY if s.demotion_class)
)


#: Distinct ISO-2 countries across the registry, in registry order.
COUNTRIES: tuple[str, ...] = tuple(dict.fromkeys(spec.country for spec in _REGISTRY))


def country_for_exchange(code: str) -> "str | None":
    """ISO-2 country for an exchange code, or `None` for an unknown one.
    Case-insensitive, None-safe."""
    if not code:
        return None
    spec = EXCHANGES.get(str(code).upper().strip())
    return spec.country if spec is not None else None


def currency_for_exchange(code: str) -> "str | None":
    """ISO-4217 trading currency for an exchange code, or `None` for an
    unknown one. Independent of country (see module docstring)."""
    if not code:
        return None
    spec = EXCHANGES.get(str(code).upper().strip())
    return spec.currency if spec is not None else None


def exchanges_for_country(country: str) -> "tuple[str, ...]":
    """Every exchange code registered under ISO-2 *country*, in registry
    order. Empty tuple for an unknown country."""
    cc = str(country or "").upper().strip()
    return tuple(spec.code for spec in _REGISTRY if spec.country == cc)


def exchanges_for_segment(segment: str) -> tuple[str, ...]:
    """Every exchange code registered under *segment* (`"equity"` /
    `"commodity"`), in registry order. A pure membership filter on
    `ExchangeSpec.segment` — deliberately NOT `is_fo`/`is_commodity`,
    which are different concepts (derivatives-eligible, lot-denominated
    wire quantity) that happen to coincide with segment membership for
    every exchange registered today but are not guaranteed to stay
    coincident forever.

    This is the source `scripts/generate_exchange_artifacts.py` uses to
    regenerate `backend_config.yaml`'s `market_segments.equity.exchanges`
    / `market_segments.commodity.exchanges` lists — those two lists were
    the SIXTH independent exchange set the 2026-12-09 registry rollout
    found (missing BFO/BCD from equity, NCO from commodity), confirmed
    live via `is_segment_pending_open()` silently never pinning a
    BFO/BCD/NCO row's pre-open LTP."""
    return tuple(spec.code for spec in _REGISTRY if spec.segment == segment)


def segment_for_exchange(code: str) -> "str | None":
    """Return the market segment (`"equity"` / `"commodity"`) for an
    exchange code, or `None` for an unknown one. Pure convenience — case-insensitive
    and None-safe. `agent_engine.py:_segment_for_exchange()` is a thin
    wrapper that DELEGATES here (no duplicated copy); this module stays a
    zero-import leaf and never imports `agent_engine`."""
    if not code:
        return None
    spec = EXCHANGES.get(str(code).upper().strip())
    return spec.segment if spec is not None else None


#: Default-exchange priority when the SAME tradingsymbol is listed on more
#: than one exchange and the caller did not explicitly choose one — e.g.
#: picking a GOLD option by strike+expiry with no exchange specified, or a
#: dual-listed equity like RELIANCE typed bare. Lower rank = wins.
#:
#: 2026-12-11 (operator: "if you don't pick up exchange for commodities,
#: mcx should win... there should be priority if the same symbol is listed
#: in multiple exchanges"). Confirmed real-money incident:
#: `backend/api/routes/instruments.py`'s MCX-vs-NCO collision bug (same
#: GOLD-family tradingsymbol exists as two different real contracts on MCX
#: and NCO, NCO silently winning) caused the 2026-12-09 lot-sizing defect.
#:
#: This was ALREADY the de facto behaviour everywhere a resolver happened
#: to use `_REGISTRY`'s own row order as an implicit priority (frontend
#: `instruments.js:_buildIndexes()`'s first-write-wins dedup,
#: `_fetch_instruments()`'s explicit MCX/NCO drop) — but it was never an
#: EXPLICIT, documented contract, only an accidental byproduct of
#: `_REGISTRY`'s ordering, which exists for an unrelated reason (determinism
#: of a generated artifact — see that tuple's own comment). A future edit to
#: `_REGISTRY` (the country-code backlog, S2-S9, is explicitly flagged to
#: touch this file) could silently re-order the rows and flip which exchange
#: wins a collision, with nothing to catch it. `EXCHANGE_PRIORITY` makes the
#: contract a named, independently-documented, independently-testable thing
#: — not an implementation detail of registry array position.
#:
#: Rank matches real liquidity dominance for every same-segment pair: NSE
#: over BSE (cash equity — BSE's own equity volume is a small fraction of
#: NSE's), NFO over BFO (NSE's index/stock options overwhelmingly dominate
#: BSE's SENSEX/BANKEX options), CDS over BCD (NSE's currency-derivatives
#: segment dominates BSE's), MCX over NCO (MCX holds roughly 95-99% of
#: Indian commodity derivatives volume depending on the measure; NCO's share
#: is well under 1% as of this writing). Today's registry order already
#: happens to produce this ranking — this dict exists so that fact survives
#: a future reorder, not because the two differ right now.
EXCHANGE_PRIORITY: dict[str, int] = {code: i for i, code in enumerate(ALL_EXCHANGES)}


def exchange_priority_rank(code: str) -> int:
    """Return `code`'s default-exchange priority rank (lower wins), or a
    rank after every known exchange for an unrecognised code — so an
    unknown exchange never accidentally outranks a real one in a
    first-write-wins resolution. Case-insensitive, matching every other
    lookup in this module."""
    if not code:
        return len(EXCHANGE_PRIORITY)
    return EXCHANGE_PRIORITY.get(str(code).upper().strip(), len(EXCHANGE_PRIORITY))


# ── Token-walk / sparkline exchange set ───────────────────────────────────
# The exchanges whose instrument dumps feed the symbol->token map (sparklines,
# OHLCV / intraday token lookups, live LTP). Deliberately EXCLUDES the
# lower-priority shadow listings BCD and NCO (dead quotes; extra ~90k-row
# dumps — see the OOM incident notes). Order is the lookup order: first
# match wins. Validated against the registry so a renamed/removed exchange
# drops out instead of silently lingering.
_TOKEN_WALK_ORDER: tuple[str, ...] = ("NSE", "NFO", "BSE", "BFO", "MCX", "CDS")
SPARKLINE_EXCHANGES: tuple[str, ...] = tuple(c for c in _TOKEN_WALK_ORDER if c in EXCHANGES)


#: All-exchange instrument/historical search order: first match wins. Deliberately
#: EXCLUDES BCD and NCO (shadow listings; extra instrument dumps, see the OOM incident
#: notes), exactly the walk this path always had. Validated against the registry.
_SEARCH_FIRST: tuple[str, ...] = ("NFO", "BFO", "NSE", "BSE", "MCX", "CDS")
INSTRUMENT_SEARCH_EXCHANGES: tuple[str, ...] = tuple(c for c in _SEARCH_FIRST if c in EXCHANGES)


def token_lookup_order(exchange: "str | None") -> list[str]:
    """Exchange walk for a (symbol, exchange) -> token lookup: the requested
    exchange first, then every other `SPARKLINE_EXCHANGES` entry in order."""
    first = (exchange or "").upper().strip()
    return ([first] if first else []) + [e for e in SPARKLINE_EXCHANGES if e != first]


#: Exchange assumed for an F&O row whose payload carries none (#82). One name
#: so the many ``str(x or "NFO")`` defaults agree and can be retuned together.
DEFAULT_FO_EXCHANGE = "NFO"


def exch_or_default(value) -> str:
    """``str(value or DEFAULT_FO_EXCHANGE)``: the exchange, or the F&O default."""
    return str(value or DEFAULT_FO_EXCHANGE)
