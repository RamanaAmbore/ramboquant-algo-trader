"""#45 (CFG-07, CFG-18): order caps and status sets have one backend home
and are exported to the generated frontend JSON."""
import json

from scripts.generate_exchange_artifacts import EXCHANGES_JSON_PATH, render_exchanges_json


def test_shared_module_is_the_single_definition():
    from backend.shared import order_limits as ol
    from backend.api import models
    from backend.api.algo import actions_preflight as pf
    assert pf.FO_FAT_FINGER_LOT_CAP is ol.FO_FAT_FINGER_LOT_CAP == 5
    assert pf.MCX_MAX_LOTS is ol.MCX_MAX_LOTS == 20
    assert models.ALGO_ORDER_TERMINAL_STATUSES is ol.ALGO_ORDER_TERMINAL_STATUSES
    assert models.ALGO_ORDER_FINAL_STATUSES is ol.ALGO_ORDER_FINAL_STATUSES


def test_terminal_union_covers_broker_and_algo_vocab():
    from backend.shared import order_limits as ol
    assert "EXPIRED" in ol.ORDER_TERMINAL_STATUSES
    assert {"COMPLETE", "FILLED", "CANCELLED", "REJECTED", "UNFILLED",
            "CANCEL_FAILED"} <= ol.ORDER_TERMINAL_STATUSES
    assert ol.ALGO_ORDER_FINAL_STATUSES <= ol.ORDER_TERMINAL_STATUSES


def test_generated_json_carries_limits_and_statuses():
    payload = json.loads(render_exchanges_json())
    assert payload["order_limits"] == {"fo_fat_finger_lot_cap": 5, "mcx_max_lots": 20}
    st = payload["order_status"]
    assert "EXPIRED" in st["terminal"] and "FILLED" in st["final"]
    assert st["terminal"] == sorted(st["terminal"])
    assert json.loads(EXCHANGES_JSON_PATH.read_text()) == payload
