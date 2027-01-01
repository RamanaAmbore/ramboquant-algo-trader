"""USD/INR for the config `macros` block, taken from the live FX table (#41
CFG-35: no hand-kept rate beside the fetched one)."""
from backend.shared.helpers import fx_rates
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


async def with_live_usd_inr(macros: dict) -> dict:
    """*macros* with `inr_usd` / `inr_usd_as_of` from the FX table. Both keys
    are absent when no rate under 7 days old exists."""
    out = {k: v for k, v in macros.items() if k not in ("inr_usd", "inr_usd_as_of")}
    try:
        snap = await fx_rates.get_fx_rates()
        usd_per_inr = (snap.get("rates") or {}).get("USD")
        if usd_per_inr and usd_per_inr > 0:
            out["inr_usd"] = round(1 / usd_per_inr, 2)
            out["inr_usd_as_of"] = str(snap.get("as_of") or "")[:10]
    except Exception as e:
        logger.warning(f"[FX-MACROS] USD/INR unavailable: {e}")
    return out
