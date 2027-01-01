"""
Instruments endpoint — Kite master instrument dump for client-side autocomplete.

GET /api/instruments    — full instrument list, cached daily (refreshed at 08:00 IST)

Returns a trimmed list suitable for symbol autocomplete:
  [
    {"s": "RELIANCE", "e": "NSE", "t": "EQ", "ls": 1, "ts": 0.05},
    {"s": "NIFTY25APR0322500CE", "e": "NFO", "t": "CE", "u": "NIFTY",
     "x": "2026-04-03", "k": 22500, "ls": 50, "ts": 0.05},
    ...
  ]

Field abbreviations keep payload small:
  s  = tradingsymbol
  e  = exchange
  t  = instrument_type (EQ / FUT / CE / PE)
  u  = underlying name (options/futures only)
  x  = expiry (YYYY-MM-DD, options/futures only)
  k  = strike (options only)
  ls = lot_size
  ts = tick_size
"""

import re as _re
from datetime import date
from backend.shared.helpers.date_time_utils import timestamp_indian
from typing import Optional

import msgspec
from litestar import Controller, get
from litestar.exceptions import HTTPException
from backend.api.helpers.http_errors import internal_http_error

from backend.api.auth_guard import auth_or_demo_guard
from backend.api.cache import get_or_fetch
from backend.shared.exchanges import ALL_EXCHANGES, FO_EXCHANGES
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_TTL_SECONDS = 86400  # 24 h — background task re-warms daily at 08:00 IST
# 2026-12-09: widened from the old 5-exchange literal (NSE, NFO, BSE,
# MCX, CDS) to the full canonical registry (adds BFO, NCO, BCD) —
# confirmed STALE DRIFT, not an intentional restriction (see
# `backend/shared/exchanges.py`'s own docstring). This drives one real
# `broker.instruments(exch)` Kite API call per exchange in `_fetch_instruments()`
# below, so widening adds 3 more such calls per daily cache-warm cycle
# (TTL 86400s, pre-warmed at 08:00 IST by a background task per this
# module's own docstring) — a bounded, once-a-day cost, not a live-request
# hot path under normal operation; flagged here since a cold cache (TTL
# expiry before the next warm) would pay this cost inline on the first
# request instead.
_EXCHANGES   = tuple(ALL_EXCHANGES)

# Option-chain subset ("instruments_chain" cache): NFO + MCX only, exactly as
# before. Measured 2026-12-15: that is already 53,502 rows (prod log), over
# the old ~50K budget. Adding BFO (SENSEX/BANKEX) and CDS (USDINR...) would
# add roughly 20K more rows; deferred on purpose because of the OOM incident
# note (instrument dumps are heavy) — SENSEX/BANKEX/USDINR chains stay blank
# until that growth is measured on the server. NCO is excluded permanently
# (dead contracts shadowed by MCX); BCD is expired/empty.
CHAIN_EXCHANGES = ("NFO", "MCX")

# MCX commodity lot-size overrides. Kite Connect's `kite.instruments("MCX")`
# response returns `lot_size=1` for every commodity contract — the actual
# contract size (e.g. CRUDEOIL = 100 barrels, NATURALGAS = 1250 mmBtu)
# isn't exposed via the API. Without this override, the OrderTicket on a
# 2-lot CRUDEOIL position (200 qty) renders as "Lots: 200" instead of
# "Lots: 2 (× 100 = 200)" because lotSize defaults to 1.
#
# Keyed by Kite's `name` field (the underlying ticker). Add commodities
# here as the trader desk verifies their contract size. The override
# applies to FUT and CE/PE rows alike (options on commodity contracts use
# the same multiplier as the underlying future).
#
# References: MCX contract specs at
#   https://www.mcxindia.com/products/bullion/mcx-products
_MCX_LOT_OVERRIDES = {
    'CRUDEOIL':   100,     # 100 barrels per lot
    'CRUDE OIL':  100,     # space-variant alias (Kite `name` field may differ)
    'CRUDEOILM':  10,      # mini: 10 barrels
    'CRUDE OIL M': 10,     # space-variant alias
    'NATURALGAS': 1250,    # 1250 mmBtu per lot
    'NATURAL GAS': 1250,   # space-variant alias
    'NATGASMINI': 250,     # mini: 250 mmBtu
    'NAT GAS MINI': 250,   # space-variant alias
    'GOLD':       100,     # 100 grams per lot
    'GOLDM':      10,      # mini: 10 grams
    'GOLD M':     10,      # space-variant alias
    'GOLDGUINEA': 8,       # 8 grams
    'GOLD GUINEA': 8,      # space-variant alias
    'GOLDPETAL':  1,       # 1 gram
    'GOLD PETAL': 1,       # space-variant alias
    'SILVER':     30,      # 30 kg per lot
    'SILVERM':    5,       # 5 kg
    'SILVER M':   5,       # space-variant alias
    'SILVERMIC':  1,       # 1 kg
    'SILVER MIC': 1,       # space-variant alias
    'COPPER':     2500,    # 2500 kg
    'ZINC':       5000,    # 5000 kg
    'LEAD':       5000,    # 5000 kg
    'ALUMINIUM':  5000,    # 5000 kg
    'NICKEL':     1500,    # 1500 kg
    'MENTHAOIL':  360,     # 360 kg
    'MENTHA OIL': 360,     # space-variant alias
    'COTTON':     185,     # 185 bales (verify per contract)
    'CPO':        10,      # 10 mt
    # Genuine lot-1 roots (Kite reports 1); listed so preflight's lot-1
    # allowlist (derived from entries == 1) covers them.
    'ALUMINI':    1,
    'ZINCMINI':   1,
    'GOLDTEN':    1,
    'SILVER100':  1,
    'MCXBULLDEX': 1,
}


class Instrument(msgspec.Struct, omit_defaults=True):
    s: str                        # tradingsymbol
    e: str                        # exchange
    t: str                        # instrument_type (EQ / FUT / CE / PE)
    ls: int                       # lot_size
    ts: float                     # tick_size
    u: Optional[str]  = None      # underlying name
    x: Optional[str]  = None      # expiry YYYY-MM-DD
    k: Optional[float] = None     # strike


class InstrumentsResponse(msgspec.Struct):
    cycle_date: str
    count: int
    items: list[Instrument]


def _fetch_exchange_raw(exch: str, kite_accts: list) -> "list | None":
    """Attempt to fetch the Kite instrument dump for one exchange.

    Walks every loaded Kite account and returns the first non-empty
    Kite-shaped response, or None when all accounts fail / return empty.
    Logs warnings on every failure; caller skips the exchange on None.

    NEVER falls over to Dhan/Groww — a partial Kite cache is strictly
    better than a poisoned schema with missing instrument_type/name fields.
    """
    from backend.brokers.registry import get_broker
    _last_err: Exception | None = None
    for _acct in kite_accts:
        try:
            broker = get_broker(_acct)
            _resp = broker.instruments(exch)
        except Exception as e:
            _last_err = e
            continue
        if not _resp:
            continue
        # Kite-shape sanity check: `instrument_type` must be present on row 0.
        if not isinstance(_resp[0], dict) or "instrument_type" not in _resp[0]:
            logger.warning(
                f"Instruments: {exch} on {_acct} returned non-Kite shape "
                f"({list(_resp[0].keys()) if isinstance(_resp[0], dict) else type(_resp[0]).__name__}) "
                f"— trying next account"
            )
            continue
        return _resp
    # All accounts failed or empty.
    if _last_err is not None:
        logger.warning(f"Instruments: {exch} fetch failed on every Kite account: {_last_err}")
    else:
        logger.warning(f"Instruments: {exch} returned no usable data on any Kite account")
    return None


def _mcx_lot_size(inst: dict, itype: str, ls_raw: int, mcx_diag_logged: set) -> int:
    """Apply MCX lot-size override and emit one diagnostic log per derivative type.

    Returns the resolved lot size (may equal `ls_raw` when no override exists).
    `mcx_diag_logged` is mutated in-place to prevent duplicate log lines per cycle.
    """
    if itype in ("CE", "PE", "FUT") and itype not in mcx_diag_logged:
        mcx_diag_logged.add(itype)
        logger.info(
            f"[MCX-INSTR-DIAG] kind={itype} "
            f"tradingsymbol={inst.get('tradingsymbol')} "
            f"name='{inst.get('name')}' "
            f"lot_size={inst.get('lot_size')}"
        )
    return _MCX_LOT_OVERRIDES.get((inst.get("name") or "").upper(), ls_raw)


def _build_instrument_row(inst: dict, exch: str, mcx_diag_logged: set) -> Instrument:
    """Construct a single Instrument struct from one raw Kite instrument dict.

    Applies MCX lot-size overrides and emits one diagnostic log line per
    MCX derivative type per fetch cycle (tracked via mcx_diag_logged set).
    """
    itype   = inst.get("instrument_type", "")
    expiry  = inst.get("expiry")
    strike  = inst.get("strike")
    ls_raw  = int(inst.get("lot_size") or (0 if exch in FO_EXCHANGES else 1))  # #72: 0 = unknown
    if exch == "MCX":
        ls_raw = _mcx_lot_size(inst, itype, ls_raw, mcx_diag_logged)
    return Instrument(
        s=inst["tradingsymbol"],
        e=inst["exchange"],
        t=itype,
        ls=ls_raw,
        ts=float(inst.get("tick_size") or 0.05),
        u=inst.get("name") or None,
        x=expiry.isoformat() if isinstance(expiry, date) else (expiry or None),
        k=float(strike) if strike not in (None, 0, 0.0) else None,
    )


def _build_expiries_index(items: list) -> "dict[str, list[str]]":
    """Build tradingsymbol-prefix → sorted ISO expiry list from instruments items.

    Keys by stripping digits from tradingsymbol (mirrors frontend virtual root derivation).
    CE/PE only; instruments with no expiry or a past expiry are skipped so that
    stale persisted instrument data can never return expired contracts to the chain tab.
    """
    today_iso = timestamp_indian().date().isoformat()
    idx: dict[str, set[str]] = {}
    for inst in items:
        if inst.t not in ("CE", "PE") or not inst.x:
            continue
        if inst.x < today_iso:
            continue
        key = _re.sub(r'\d.*', '', inst.s)
        if key:
            idx.setdefault(key, set()).add(inst.x)
    return {u: sorted(xs) for u, xs in idx.items()}


def _fetch_instruments() -> InstrumentsResponse:
    """Fetch full instrument dump from Kite across all relevant exchanges.

    Must use a Kite broker — Dhan/Groww instruments() return a different dict
    schema (no `instrument_type` / `name` fields) which would leave every
    instrument with t='' and break the movers underlyings universe.
    When RAMBOQ_USE_CONN_SERVICE=1, get_broker() returns RemoteBroker stubs
    that proxy through conn_service, so the Kite filter still applies.

    Kite-only walk (Jul 2026 defect fix): iterate ALL loaded Kite accounts
    explicitly; break on first success per exchange. NEVER fall over to
    Dhan/Groww — a partial Kite cache is strictly better than a poisoned
    Dhan cache with missing instrument_type/name/expiry/strike fields.
    """
    from backend.brokers.registry import _loaded_accounts, _broker_id_for
    accts = _loaded_accounts()
    kite_accts = [a for a in accts if _broker_id_for(a) in {"zerodha_kite", "kite"}]
    if not kite_accts:
        logger.warning("Instruments: no Kite account loaded — dump unavailable")
        return InstrumentsResponse(cycle_date="", count=0, items=[])

    items: list[Instrument] = []
    for exch in _EXCHANGES:
        raw = _fetch_exchange_raw(exch, kite_accts)
        if raw is None:
            continue
        # MCX diagnostic set: one log line per derivative type per cycle.
        _mcx_diag_logged: set[str] = set()
        for inst in raw:
            items.append(_build_instrument_row(inst, exch, _mcx_diag_logged))

    # 2026-12-11 fix: drop an NCO row whenever its tradingsymbol collides
    # with an MCX row (real live incident, confirmed on prod). NCO was
    # added to `_EXCHANGES` 2026-12-09 (see that commit's own note above)
    # so NCO contracts become searchable, but a handful of GOLD-family
    # names exist as TWO DIFFERENT REAL CONTRACTS that happen to share an
    # identical tradingsymbol string across MCX and NCO (confirmed:
    # GOLDM26DEC125000CE is MCX-expiry 2026-12-29 vs NCO-expiry
    # 2026-12-17; GOLDM27JANFUT is MCX-expiry 2027-01-05 vs NCO-expiry
    # 2027-01-27). Kite's raw NCO lot_size for these also comes back as 1
    # — the MCX lot-size override table above is MCX-scoped only, so it
    # never patches the NCO row either.
    #
    # Every symbol-keyed lookup over this SAME cache (keyed "instruments"
    # via get_or_fetch below) is last-write-wins with no exchange
    # disambiguation — frontend's `getInstrument()` AND backend's
    # `_instrument_index()` (feeds `_real_expiry_date_for_symbol`, the
    # expiry pre-close alert and `expiry-day-mcx-itm-auto-close`) alike.
    # Before this fix, NCO's row silently won in both: the frontend served
    # the wrong lot_size (producing drastically oversized live orders —
    # confirmed: a rejected qty=10000 MARGIN_SHORTFALL order on a
    # lot_size=100 symbol), and the backend resolved the wrong real expiry
    # date for the SAME symbols, which would have staged (or missed) an
    # expiry auto-close hold on the wrong calendar day.
    #
    # MCX is the primary, actively-traded venue for these names, so the
    # colliding NCO row is dropped outright rather than letting array
    # order decide the winner — explicit, not dependent on `_EXCHANGES`'
    # iteration order (which the country-code backlog, S2-S9, may later
    # edit). A non-colliding NCO symbol (no MCX row of the same name) is
    # kept, unaffected.
    # 2026-12-15 audit: kept deliberately even though `derivatives._instrument_index`
    # now ranks by `exchange_priority_rank()`. The drop still guards the symbol-keyed
    # consumers that have no ranking (frontend `_byTradingsymbol` Map, other
    # symbol-keyed lookups over this cache) and trims the cached payload; it cannot
    # be shown redundant, so the priority rule is the second line of defence.
    _mcx_symbols = {it.s for it in items if it.e == "MCX"}
    _nco_dropped = sum(1 for it in items if it.e == "NCO" and it.s in _mcx_symbols)
    if _nco_dropped:
        items = [it for it in items if not (it.e == "NCO" and it.s in _mcx_symbols)]
        logger.warning(
            f"[INSTRUMENTS-MCX-NCO-COLLISION] dropped {_nco_dropped} NCO row(s) "
            f"whose tradingsymbol collided with a real MCX contract of the same "
            f"name (confirmed real-money incident, 2026-12-11)"
        )

    logger.info(f"Instruments: loaded {len(items)} rows across {len(_EXCHANGES)} exchanges")
    return InstrumentsResponse(
        cycle_date=timestamp_indian().date().isoformat(),
        count=len(items),
        items=items,
    )


def _fetch_chain_instruments() -> "InstrumentsResponse | None":
    """Fetch NFO + MCX instruments only — subset used by chain-quotes.

    Returns ~35K rows vs 156K for the full dump, dramatically reducing
    both the payload size and the scan cost of chain-quotes lookups.
    Returns None (not an empty response) when no Kite account is loaded,
    so the background task can distinguish 'no data' from 'empty exchange'.

    Must use a Kite broker — same constraint as _fetch_instruments.
    NEVER falls over to Dhan/Groww (schema incompatibility).
    """
    from backend.brokers.registry import _loaded_accounts, _broker_id_for
    accts = _loaded_accounts()
    kite_accts = [a for a in accts if _broker_id_for(a) in {"zerodha_kite", "kite"}]
    if not kite_accts:
        logger.warning("Chain-instruments: no Kite account loaded — skipping")
        return None

    _chain_exchanges = CHAIN_EXCHANGES
    items: list[Instrument] = []
    for exch in _chain_exchanges:
        raw = _fetch_exchange_raw(exch, kite_accts)
        if raw is None:
            continue
        _mcx_diag_logged: set[str] = set()
        for inst in raw:
            items.append(_build_instrument_row(inst, exch, _mcx_diag_logged))

    logger.info(
        f"Chain-instruments: loaded {len(items)} rows "
        f"across {len(_chain_exchanges)} exchanges ({'+'.join(_chain_exchanges)})"
    )
    return InstrumentsResponse(
        cycle_date=timestamp_indian().date().isoformat(),
        count=len(items),
        items=items,
    )


class InstrumentsController(Controller):
    path = "/api/instruments"
    guards = [auth_or_demo_guard]

    @get("/")
    async def get_instruments(self) -> InstrumentsResponse:
        try:
            return await get_or_fetch("instruments", _fetch_instruments, ttl_seconds=_TTL_SECONDS)
        except Exception as e:
            logger.error(f"Instruments API error: {e}")
            raise internal_http_error(e, context="instruments")
