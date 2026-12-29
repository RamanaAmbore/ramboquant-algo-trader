"""The one post-FILLED hook (#56 G10)."""
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.orders")


def on_row_filled(filled_rows: list) -> None:
    """Take-profit arm and the fill_event WS push, so every FILLED writer
    (postback, truth reconcile, kill-resolve) ends the same way. Best-effort,
    never raises."""
    try:
        from backend.api.routes.orders_postback import _pb_dispatch_take_profit_and_template
        _pb_dispatch_take_profit_and_template(filled_rows)
    except Exception as e:
        logger.warning(f"on_row_filled failed: {e}")
    from backend.api.routes.orders_close_guard import announce_fill
    for row in filled_rows:
        announce_fill(row)
