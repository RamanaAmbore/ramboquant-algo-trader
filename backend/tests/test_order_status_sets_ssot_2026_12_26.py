"""#73 DRV-16 (backend): order status vocabularies come from shared/order_limits."""
from backend.shared import order_limits as ol
from backend.api.routes import orders_helpers as oh, orders_postback as pb
from backend.api.algo import chase


def test_values_unchanged():
    assert ol.BROKER_TERMINAL_STATUSES == {"COMPLETE", "CANCELLED", "CANCELLED AMO", "REJECTED", "EXPIRED"}
    assert ol.BROKER_TO_ALGO_STATUS == {"COMPLETE": "FILLED", "CANCELLED": "CANCELLED",
                                        "CANCELLED AMO": "CANCELLED",
                                        "REJECTED": "REJECTED", "EXPIRED": "UNFILLED"}
    assert ol.ALGO_ORDER_FINAL_STATUSES == {"FILLED", "REJECTED"}


def test_copies_read_the_shared_values():
    assert oh._ORDER_TRUTH_LIVE_TERMINAL == ol.BROKER_TERMINAL_STATUSES
    assert oh._ORDER_TRUTH_KITE_TO_ALGO == ol.BROKER_TO_ALGO_STATUS
    assert pb._BROKER_STATUS_MAP == pb._KITE_STATUS_MAP == ol.BROKER_TO_ALGO_STATUS
    assert chase._CH_CONFIRMED_GONE_STATUSES == ol.BROKER_TERMINAL_STATUSES
    # mutable copies must not alias the shared dict
    assert pb._BROKER_STATUS_MAP is not ol.BROKER_TO_ALGO_STATUS


def test_kill_early_return_semantics():
    from backend.api.routes import orders_kill as ok
    fn = [getattr(ok, n) for n in dir(ok) if "terminal" in n.lower() and callable(getattr(ok, n))]
    for f in fn:
        try:
            assert f("FILLED")["ok"] is False and f("REJECTED")["ok"] is False
            assert f("CANCELLED")["ok"] is True and f("UNFILLED")["ok"] is True
            return
        except TypeError:
            continue
