"""LTP gap-fill helpers split out of strategies.py (pure no-behaviour extraction)."""

from __future__ import annotations
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _strat_fill_from_ticker(symbol_exchange: dict[str, str], ltp_map: dict[str, float]) -> None:
    """Populate ltp_map from KiteTicker (zero broker quota). In-place."""
    try:
        from backend.brokers.kite_ticker import get_ticker as _get_ticker
        _ticker = _get_ticker()
        for sym in symbol_exchange:
            t = _ticker.get_ltp_by_sym(sym)
            if t is not None and t > 0:
                ltp_map[sym] = float(t)
    except Exception:
        pass


async def _strat_fill_from_broker(
    missing: list[str], symbol_exchange: dict[str, str], ltp_map: dict[str, float],
) -> None:
    """Fill ltp_map gaps via batched broker.ltp(). In-place."""
    try:
        from backend.brokers.registry import get_market_data_broker
        import asyncio as _asyncio
        broker = get_market_data_broker()
        keys = [f"{symbol_exchange[s]}:{s}" for s in missing]
        quote = await _asyncio.to_thread(broker.ltp, keys)
        for k, v in (quote or {}).items():
            sym = k.split(":", 1)[1].upper() if ":" in k else k.upper()
            lp = float(v.get("last_price") or 0.0) if isinstance(v, dict) else 0.0
            if lp > 0:
                ltp_map[sym] = lp
    except Exception as exc:
        logger.debug(f"_enrich_many_with_pnl: broker.ltp() failed: {exc}")


async def _fetch_ltp_map_for_symbols(
    symbol_exchange: dict[str, str],
) -> dict[str, float]:
    """Single batched LTP call: KiteTicker first (zero broker quota),
    then broker.ltp() for gaps.
    """
    ltp_map: dict[str, float] = {}
    if not symbol_exchange:
        return ltp_map

    _strat_fill_from_ticker(symbol_exchange, ltp_map)
    missing = [s for s in symbol_exchange if s not in ltp_map]
    if missing:
        await _strat_fill_from_broker(missing, symbol_exchange, ltp_map)
    return ltp_map
