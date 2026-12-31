"""The one request log line for POST /basket."""
from backend.api.routes.orders_helpers import logger


def _bk_log_request(data, request) -> None:
    """ONE INFO line per POST /basket (masked accounts, compact legs)."""
    try:
        from backend.api.routes.orders_helpers import _request_id_of
        from backend.shared.helpers.utils import mask_account
        parts = []
        for g in data.groups:
            acct = mask_account(str(g.account or ""))
            for lg in g.legs:
                parts.append(
                    f"{acct}:{lg.exchange}:{lg.tradingsymbol}:"
                    f"{lg.transaction_type}:q={lg.quantity}:{lg.order_type}:"
                    f"{lg.product}:p={lg.price}:exp_lot={lg.expect_lot_size}:"
                    f"disp={lg.display_symbol}")
        logger.info("[ORDER-REQ] basket req_id=%s mode=%s legs=%d [%s]",
                    _request_id_of(request), data.mode, len(parts),
                    " | ".join(parts))
    except Exception as e:
        logger.debug(f"basket request log failed: {e}")
