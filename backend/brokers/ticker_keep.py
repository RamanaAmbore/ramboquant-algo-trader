"""Tokens the direct-mode ticker keeps when the stock market closes (#142): every
commodity exchange (NCO follows MCX) and currency, which trades till 17:00."""
from backend.shared.exchanges import COMMODITY_EXCHANGES, CURRENCY_HOURS_EXCHANGES
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


async def keep_tokens(mcx_map: dict, fetch) -> set:
    """MCX tokens plus those of the other exchanges still trading; a map that cannot
    be read is skipped."""
    keep = set(mcx_map.values())
    for code in [*(c for c in COMMODITY_EXCHANGES if c != "MCX"), *CURRENCY_HOURS_EXCHANGES]:
        try:
            keep |= set((await fetch(code)).values())
        except Exception as exc:
            logger.warning(f"KiteTicker: no {code} instruments to keep: {exc}")
    return keep
