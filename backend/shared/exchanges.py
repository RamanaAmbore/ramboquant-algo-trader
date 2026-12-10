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

NO `country` field yet — that is Sprint 3 of the backlog, explicitly out of
scope for this round. Do not add one here without re-reading that document's
own sequencing rule first.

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


# Canonical order: equity-segment exchanges first (cash, then each F&O
# variant), then commodity-segment exchanges. This is the order every
# derived view below preserves — `ALL_EXCHANGES`/`FO_EXCHANGES`/
# `COMMODITY_EXCHANGES` are plain tuples, not sets, specifically so a
# generated artifact (JSON / grammar YAML enum) is deterministic and
# reviewable in a diff, never re-ordered by hash on every regeneration.
_REGISTRY: tuple[ExchangeSpec, ...] = (
    ExchangeSpec(code="NSE", segment="equity", is_fo=False, is_commodity=False),
    ExchangeSpec(code="BSE", segment="equity", is_fo=False, is_commodity=False),
    ExchangeSpec(code="NFO", segment="equity", is_fo=True, is_commodity=False),
    ExchangeSpec(code="BFO", segment="equity", is_fo=True, is_commodity=False),
    ExchangeSpec(code="CDS", segment="equity", is_fo=True, is_commodity=False),
    ExchangeSpec(code="BCD", segment="equity", is_fo=True, is_commodity=False),
    ExchangeSpec(code="MCX", segment="commodity", is_fo=True, is_commodity=True),
    ExchangeSpec(code="NCO", segment="commodity", is_fo=True, is_commodity=True),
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


def segment_for_exchange(code: str) -> "str | None":
    """Return the market segment (`"equity"` / `"commodity"`) for an
    exchange code, or `None` for an unknown one. Pure convenience — mirrors
    `agent_engine.py:_segment_for_exchange()`'s own case-insensitive,
    None-safe behaviour, but this module must not import `agent_engine`
    (that module is NOT a zero-import leaf), so the two stay independent,
    deliberately duplicated implementations of the same tiny lookup."""
    if not code:
        return None
    spec = EXCHANGES.get(str(code).upper().strip())
    return spec.segment if spec is not None else None
