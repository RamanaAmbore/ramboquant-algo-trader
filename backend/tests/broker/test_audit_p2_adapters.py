"""Audit batch P2/P3 — shared qty ceiling, Dhan/Groww order hardening,
typed auth errors, registry-derived Dhan tables, shared adapter helpers.
"""
from __future__ import annotations

import fcntl
import os
import threading
from unittest.mock import MagicMock, patch

import pytest

from backend.brokers import base as base_mod
from backend.brokers.adapters import _adapter_common as ac
from backend.brokers.adapters import dhan as dhan_mod
from backend.brokers.adapters import groww as groww_mod
from backend.brokers.adapters.dhan import DhanBroker
from backend.brokers.adapters.groww import GrowwBroker
from backend.brokers.adapters.kite import KiteBroker
from backend.brokers.errors import (
    AbsurdQtyError, BrokerAuthError, BrokerError, BrokerInputError,
    BrokerLoginError, BrokerNetworkError, BrokerOrderError,
)


# ── (9) shared absurd-qty ceiling ─────────────────────────────────────────


class TestQtyCeiling:
    def test_commodity_lots_over_50_refused(self):
        with pytest.raises(AbsurdQtyError) as ei:
            base_mod.check_qty_ceiling("MCX", 51, "GOLD", False)
        # typed input error AND legacy ValueError
        assert isinstance(ei.value, BrokerInputError)
        assert isinstance(ei.value, ValueError)

    def test_nco_is_commodity(self):
        with pytest.raises(AbsurdQtyError):
            base_mod.check_qty_ceiling("NCO", 60, "X", False)

    def test_commodity_at_ceiling_ok(self):
        base_mod.check_qty_ceiling("MCX", 50, "GOLD", False)

    def test_close_intent_bypasses_both(self):
        base_mod.check_qty_ceiling("MCX", 500, "GOLD", True)
        base_mod.check_qty_ceiling("NFO", 900_000, "NIFTY", True)

    @pytest.mark.parametrize("exch", ["NFO", "BFO", "CDS", "BCD"])
    def test_contract_fo_over_50000_refused_for_every_registry_fo_exchange(self, exch):
        with pytest.raises(AbsurdQtyError):
            base_mod.check_qty_ceiling(exch, 50_001, "SYM", False)
        base_mod.check_qty_ceiling(exch, 50_000, "SYM", False)

    def test_cash_exchanges_have_no_ceiling(self):
        base_mod.check_qty_ceiling("NSE", 10_000_000, "RELIANCE", False)

    def test_contract_unit_converts_with_lot_size(self):
        # Groww sends contracts: 100 contracts @ lot 100 = 1 lot -> fine
        base_mod.check_qty_ceiling("MCX", 100, "GOLD", False, lot_size=100, qty_unit="contracts")
        with pytest.raises(AbsurdQtyError):
            base_mod.check_qty_ceiling("MCX", 6000, "GOLD", False, lot_size=100, qty_unit="contracts")

    def test_contract_unit_unknown_lot_size_skips(self):
        # one GOLD lot > 50 contracts; without lot_size we must not refuse
        base_mod.check_qty_ceiling("MCX", 9999, "GOLD", False, lot_size=0, qty_unit="contracts")

    def test_kite_wrapper_delegates(self):
        from backend.brokers.adapters.kite import _check_kite_qty_ceiling
        with pytest.raises(AbsurdQtyError):
            _check_kite_qty_ceiling("MCX", 51, "GOLD", False)
        _check_kite_qty_ceiling("MCX", 51, "GOLD", True)


# ── shared helpers ────────────────────────────────────────────────────────


class TestAdapterCommon:
    def test_refuse_amo(self):
        kw = {"variety": "amo"}
        with pytest.raises(NotImplementedError, match="Dhan adapter does not yet route AMO"):
            ac.refuse_amo(kw, "Dhan")
        assert "variety" not in kw
        assert ac.refuse_amo({"variety": "Regular"}, "Dhan") == "regular"
        assert ac.refuse_amo({}, "Groww") == "regular"

    @pytest.mark.parametrize("bad", [0, -1, None, "", "abc"])
    def test_require_positive_qty_refuses(self, bad):
        with pytest.raises(BrokerInputError):
            ac.require_positive_qty(bad, "Dhan")

    def test_require_positive_qty_ok(self):
        assert ac.require_positive_qty("3", "Dhan") == 3
        assert ac.require_positive_qty(2.0, "Groww") == 2

    def test_status_row_indicates_open(self):
        f = ac.status_row_indicates_open
        assert f({"segment": "nse_eq", "status": "OPEN"}, ("NSE_EQ",), ("segment",), ("status",))
        assert not f({"segment": "NSE_EQ", "status": "CLOSED"}, ("NSE_EQ",), ("segment",), ("status",))
        assert f({"segment": "NSE_EQ", "status": True}, ("NSE_EQ",), ("segment",), ("status",))
        assert not f({"segment": "NSE_EQ", "status": False}, ("NSE_EQ",), ("segment",), ("status",))
        assert not f({"segment": "OTHER", "status": "OPEN"}, ("NSE_EQ",), ("segment",), ("status",))
        # secondary status key + secondary segment key
        assert f({"exchange": "NSE", "trading_status": "ACTIVE"}, ("NSE",),
                 ("segment", "exchange"), ("status", "trading_status"))
        assert not f({"segment": "NSE", "status": 5}, ("NSE",), ("segment",), ("status",))
        assert not f({"segment": "NSE"}, ("NSE",), ("segment",), ("status",))

    def test_first_float_or_none(self):
        assert ac.first_float_or_none(None, "", "x", "2.5") == 2.5
        assert ac.first_float_or_none(0, 5) == 0.0   # a real zero is kept
        assert ac.first_float_or_none(None, "") is None
        assert ac.first_float_or_none() is None

    def test_log_raw_keys_once(self):
        log, seen = MagicMock(), set()
        ac.log_raw_keys_once(seen, "A", "Dhan", {"b": 1, "a": 2}, log)
        ac.log_raw_keys_once(seen, "A", "Dhan", {"b": 1}, log)
        assert log.info.call_count == 1
        assert "['a', 'b']" in log.info.call_args[0][0]
        ac.log_raw_keys_once(seen, "B", "Dhan", [1], log)
        assert "list" in log.info.call_args[0][0]

    def test_log_raw_keys_once_never_raises(self):
        log = MagicMock()
        log.info.side_effect = RuntimeError("boom")
        ac.log_raw_keys_once(set(), "A", "Dhan", {}, log)

    def test_margins_per_order_error_row_is_none_not_zero(self):
        log = MagicMock()

        def one(o):
            if o["tradingsymbol"] == "BAD":
                raise RuntimeError("nope")
            return {"total": 5.0}

        out = ac.margins_per_order(
            [{"tradingsymbol": "OK"}, {"tradingsymbol": "BAD"}], one, log, "X")
        assert out[0] == {"total": 5.0}
        assert out[1] == {"total": None, "error": "nope", "raw": None}
        log.warning.assert_called_once()

    def test_flock_poll_acquires_and_times_out(self, tmp_path):
        p = tmp_path / "l.lock"
        a = open(p, "a+")
        b = open(p, "a+")
        try:
            ac.flock_poll(a, fcntl.LOCK_EX, timeout_s=1, poll_s=0.01,
                          timeout_exc=lambda: TimeoutError("t"))
            with pytest.raises(TimeoutError):
                ac.flock_poll(b, fcntl.LOCK_EX, timeout_s=0.05, poll_s=0.01,
                              timeout_exc=lambda: TimeoutError("t"))
        finally:
            a.close()
            b.close()

    def test_connections_locks_use_shared_poll(self, tmp_path):
        from backend.brokers import connections as c
        with patch.object(c, "_LOCK_DIR", str(tmp_path)):
            with c._cross_process_login_lock("ACC:1"):
                assert os.path.exists(tmp_path / "ACC_1.lock")
        with patch.object(c, "_TOKEN_CACHE_PATH", tmp_path / "tok.json"):
            with c._cache_file_lock(shared=True):
                pass
            with c._cache_file_lock():
                pass

    def test_connections_lock_timeout_message(self, tmp_path):
        from backend.brokers import connections as c
        holder = open(tmp_path / "ACC.lock", "a+")
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        try:
            with patch.object(c, "_LOCK_DIR", str(tmp_path)), \
                    patch.object(c, "_LOCK_TIMEOUT_S", 0.05), \
                    patch.object(c, "_LOCK_POLL_S", 0.01):
                with pytest.raises(BrokerNetworkError, match="login lock timeout"):
                    with c._cross_process_login_lock("ACC"):
                        pass
        finally:
            holder.close()


# ── Dhan ──────────────────────────────────────────────────────────────────


def _dhan(sdk=None):
    conn = MagicMock()
    conn.account = "DH1"
    conn.get_dhan_conn.return_value = sdk if sdk is not None else MagicMock()
    return DhanBroker(conn=conn), conn


class TestDhanTables:
    def test_exchange_table_derived_and_excludes_currency_and_nco(self):
        assert dhan_mod._EXCHANGE_TO_DHAN == {
            "NSE": "NSE_EQ", "BSE": "BSE_EQ", "NFO": "NSE_FNO",
            "BFO": "BSE_FNO", "MCX": "MCX_COMM",
        }

    @pytest.mark.parametrize("exch", ["CDS", "BCD", "NCO", "XYZ", ""])
    def test_unsupported_exchange_is_typed_input_error(self, exch):
        with pytest.raises(BrokerInputError):
            dhan_mod._dhan_exchange(exch)

    def test_place_order_unsupported_exchange_typed(self):
        b, _ = _dhan()
        for exch in ("CDS", "BCD", "NCO"):
            with pytest.raises(BrokerInputError):
                b.place_order(exchange=exch, tradingsymbol="X", quantity=1,
                              transaction_type="BUY")

    def test_segment_map_from_registry(self):
        assert dhan_mod._dhan_exchange_to_segment("MCX_COMM") == "commodity"
        assert dhan_mod._dhan_exchange_to_segment("NSE_CURRENCY") == "equity"
        assert dhan_mod._dhan_exchange_to_segment("NSE_FNO") == "equity"
        # a Kite exchange code resolves through the registry too
        assert dhan_mod._dhan_exchange_to_segment("NCO") == "commodity"
        assert dhan_mod._dhan_exchange_to_segment("nse") == "equity"
        assert dhan_mod._dhan_exchange_to_segment("???") == "equity"
        assert "IDX_I" not in dhan_mod._DHAN_SEGMENT_MAP

    def test_market_status_table_derived(self):
        t = dhan_mod._XCHG_TO_DHAN_MARKET_STATUS
        assert t["NSE"] == ("NSE_EQ",)
        assert t["MCX"] == ("MCX_COMM",)
        assert t["CDS"] == ("NSE_CURRENCY",)
        assert t["BCD"] == ("BSE_CURRENCY",)

    def test_nco_trade_is_lot_scaled_like_mcx(self):
        dhan_mod._DHAN_LOT_BY_SECURITY["SID9"] = 100
        try:
            rows = dhan_mod._normalise_trades({"data": [
                {"securityId": "SID9", "tradingSymbol": "GOLD-FUT", "tradedQuantity": 2,
                 "exchangeSegment": "NSE_COMM", "exchange": "NCO", "transactionType": "BUY"},
                {"securityId": "SID9", "tradingSymbol": "GOLD-FUT", "tradedQuantity": 3,
                 "exchangeSegment": "MCX_COMM", "exchange": "MCX"},
                {"securityId": "SID9", "tradingSymbol": "X", "tradedQuantity": 4,
                 "exchangeSegment": "NSE_EQ", "exchange": "NSE"},
            ]})
        finally:
            dhan_mod._DHAN_LOT_BY_SECURITY.pop("SID9", None)
        assert [r["quantity"] for r in rows] == [200, 300, 4]


class TestDhanPlaceOrder:
    KW = dict(exchange="NFO", tradingsymbol="NIFTYX", security_id="1",
              transaction_type="BUY", order_type="MARKET", product="NRML")

    @pytest.mark.parametrize("qty", [0, -5, None])
    def test_non_positive_qty_refused_before_sdk(self, qty):
        sdk = MagicMock()
        b, conn = _dhan(sdk)
        with pytest.raises(BrokerInputError):
            b.place_order(quantity=qty, **self.KW)
        conn.get_dhan_conn.assert_not_called()

    def test_absurd_qty_refused_unless_close(self):
        sdk = MagicMock()
        sdk.place_order.return_value = {"status": "success", "data": {"orderId": "9"}}
        b, _ = _dhan(sdk)
        with pytest.raises(AbsurdQtyError):
            b.place_order(quantity=60_000, **self.KW)
        assert b.place_order(quantity=60_000, intent="close", **self.KW) == "9"

    def test_mcx_lot_ceiling(self):
        sdk = MagicMock()
        b, _ = _dhan(sdk)
        kw = dict(self.KW, exchange="MCX")
        with pytest.raises(AbsurdQtyError):
            b.place_order(quantity=51, **kw)

    def test_amo_refused(self):
        b, _ = _dhan()
        with pytest.raises(NotImplementedError):
            b.place_order(quantity=1, variety="amo", **self.KW)

    def test_valid_order_sends_int_qty(self):
        sdk = MagicMock()
        sdk.place_order.return_value = {"status": "success", "data": {"orderId": "7"}}
        b, _ = _dhan(sdk)
        assert b.place_order(quantity="3", **self.KW) == "7"
        assert sdk.place_order.call_args.kwargs["quantity"] == 3


class TestDhanModifyPriceOnly:
    def _broker(self, status_row):
        sdk = MagicMock()
        sdk.modify_order.return_value = {"status": "success"}
        b, _ = _dhan(sdk)
        b.order_status = MagicMock(return_value=status_row)
        return b, sdk

    def test_price_only_fills_qty_and_type_from_order_status(self):
        b, sdk = self._broker({"quantity": 75, "order_type": "STOP_LOSS"})
        assert b.modify_order("O1", price=101.5) == "O1"
        kw = sdk.modify_order.call_args.kwargs
        assert kw["quantity"] == 75
        assert kw["order_type"] == "STOP_LOSS"
        assert kw["price"] == 101.5
        assert kw["trigger_price"] is None

    def test_kite_style_type_is_mapped(self):
        b, sdk = self._broker({})
        b.modify_order("O1", price=1.0, quantity=5, order_type="SL")
        assert sdk.modify_order.call_args.kwargs["order_type"] == "STOP_LOSS"
        b.order_status.assert_not_called()

    def test_unresolvable_current_order_refuses_instead_of_sending_none(self):
        b, sdk = self._broker({})
        with pytest.raises(BrokerOrderError):
            b.modify_order("O1", price=1.0)
        sdk.modify_order.assert_not_called()

    def test_order_status_failure_refuses(self):
        b, sdk = self._broker({})
        b.order_status.side_effect = RuntimeError("down")
        with pytest.raises(BrokerOrderError):
            b.modify_order("O1", price=1.0)

    def test_rejection_is_order_error(self):
        sdk = MagicMock()
        sdk.modify_order.return_value = {"status": "failure", "code": "DH-1", "remarks": "x"}
        b, _ = _dhan(sdk)
        with pytest.raises(BrokerOrderError):
            b.modify_order("O1", quantity=1, order_type="LIMIT", price=1.0)
        sdk.modify_order.return_value = None
        with pytest.raises(BrokerOrderError):
            b.modify_order("O1", quantity=1, order_type="LIMIT", price=1.0)


class TestDhanTypedAuthFailure:
    def test_persistent_auth_failure_is_broker_auth_error(self):
        bad = {"status": "failure", "remarks": "Invalid Token DH-906"}
        sdk = MagicMock()
        sdk.get_order_list.return_value = bad
        b, conn = _dhan(sdk)
        conn._conn_created_at = None
        conn.get_dhan_conn.return_value = sdk
        with patch.object(dhan_mod, "_check_dhan_rotation_pattern"):
            with pytest.raises(BrokerAuthError) as ei:
                b.orders()
        assert isinstance(ei.value, BrokerLoginError)
        assert isinstance(ei.value, RuntimeError)   # legacy catch sites keep working

    def test_place_order_preserves_the_auth_type(self):
        bad = {"status": "failure", "remarks": "Invalid Token DH-906"}
        sdk = MagicMock()
        sdk.place_order.return_value = bad
        b, conn = _dhan(sdk)
        conn._conn_created_at = None
        with patch.object(dhan_mod, "_check_dhan_rotation_pattern"):
            with pytest.raises(BrokerAuthError):
                b.place_order(quantity=1, exchange="NFO", tradingsymbol="X",
                              security_id="1", transaction_type="BUY")

    def test_login_cooloff_raises_typed_error(self):
        import time
        from backend.brokers.connections import DhanConnection
        conn = DhanConnection.__new__(DhanConnection)
        conn.account = "DH1"
        conn._login_blocked_until = time.time() + 100
        conn._dhan = None
        with pytest.raises(BrokerAuthError):
            conn._check_login_rate_limit(True)
        with pytest.raises(BrokerLoginError):
            conn._check_login_rate_limit(False)
        conn._dhan = object()
        assert conn._check_login_rate_limit(False) is conn._dhan


class TestDhanLtpHasNoDeadRetry:
    def test_ltp_failure_still_returns_empty(self):
        b, _ = _dhan()
        with patch.object(dhan_mod, "_ensure_dhan_instruments", side_effect=ConnectionError("x")):
            assert b.ltp(["NSE:X"]) == {}
        assert not hasattr(DhanBroker.ltp, "__wrapped__")
        assert b.quote(["NSE:X"]) == {}


# ── Groww ─────────────────────────────────────────────────────────────────


def _groww(sdk=None):
    conn = MagicMock()
    conn.account = "GW1"
    conn._source_ip = None
    b = GrowwBroker.__new__(GrowwBroker)
    b._conn = conn
    b._last_req, b._last_resp = {}, {}
    b._groww_override = sdk
    return b


class TestGrowwOrders:
    KW = dict(exchange="NSE", tradingsymbol="X", transaction_type="BUY",
              order_type="MARKET", product="MIS")

    def test_zero_qty_refused_before_sdk(self):
        sdk = MagicMock()
        b = _groww(sdk)
        with patch.object(GrowwBroker, "groww", new=sdk):
            with pytest.raises(BrokerInputError):
                b.place_order(quantity=0, **self.KW)
        sdk.place_order.assert_not_called()

    def test_amo_refused(self):
        b = _groww(MagicMock())
        with pytest.raises(NotImplementedError):
            b.place_order(quantity=1, variety="amo", **self.KW)

    def test_commodity_ceiling_needs_lot_size(self):
        sdk = MagicMock()
        sdk.place_order.return_value = {"data": {"groww_order_id": "G1"}}
        b = _groww(sdk)
        kw = dict(self.KW, exchange="MCX")
        with patch.object(GrowwBroker, "groww", new=sdk):
            # contracts with unknown lot size: not refused
            assert b.place_order(quantity=6000, **kw) == "G1"
            with pytest.raises(AbsurdQtyError):
                b.place_order(quantity=6000, lot_size=100, **kw)
            assert b.place_order(quantity=6000, lot_size=100, intent="close", **kw) == "G1"
            with pytest.raises(AbsurdQtyError):
                b.place_order(quantity=60_000, **dict(self.KW, exchange="NFO"))

    def test_cancel_gtt_bad_exchange_is_value_error_not_unbound(self):
        b = _groww(MagicMock())
        with pytest.raises(ValueError, match="No Groww exchange"):
            b.cancel_gtt("123", exchange="XYZ")

    def test_get_gtts_page_cap(self):
        sdk = MagicMock()
        row = {"smart_order_id": "1"}
        sdk.get_smart_order_list.return_value = {"data": {"orders": [row] * 50}}
        b = _groww(sdk)
        with patch.object(GrowwBroker, "groww", new=sdk), \
                patch.object(groww_mod, "_extract_groww_gtt_rows", return_value=[row] * 50), \
                patch.object(groww_mod, "_normalise_groww_gtt_row", side_effect=lambda r: r), \
                patch.object(GrowwBroker, "_GROWW_ORDER_LIST_MAX_PAGES", 3):
            out = b.get_gtts()
        assert len(out) == 150
        assert sdk.get_smart_order_list.call_count == 3

    def test_get_gtts_stops_on_short_page(self):
        sdk = MagicMock()
        b = _groww(sdk)
        with patch.object(GrowwBroker, "groww", new=sdk), \
                patch.object(groww_mod, "_extract_groww_gtt_rows", return_value=[{"a": 1}]), \
                patch.object(groww_mod, "_normalise_groww_gtt_row", side_effect=lambda r: r):
            assert len(b.get_gtts()) == 1
        assert sdk.get_smart_order_list.call_count == 1

    def test_basket_margins_error_row_and_shape(self):
        sdk = MagicMock()
        sdk.get_order_margin_details.side_effect = [
            {"total_requirement": 1000.0, "span_margin_required": 600.0},
            RuntimeError("boom"),
        ]
        b = _groww(sdk)
        with patch.object(GrowwBroker, "groww", new=sdk):
            out = b.basket_order_margins([
                {"exchange": "NFO", "tradingsymbol": "A", "quantity": 1},
                {"exchange": "NFO", "tradingsymbol": "B", "quantity": 1},
            ])
        assert out[0]["total"] == 1000.0 and out[0]["var"] == 600.0
        assert out[0]["exposure"] is None and out[0]["available"] == {"cash": None}
        assert out[1] == {"total": None, "error": "boom", "raw": None}

    def test_ltp_has_no_dead_retry_decorator(self):
        assert not hasattr(GrowwBroker.ltp, "__wrapped__")

    def test_status_row_helpers_keep_behaviour(self):
        assert groww_mod._groww_row_indicates_open(
            {"segment": "CASH", "status": "OPEN"}, ("CASH",))
        assert groww_mod._groww_row_indicates_open(
            {"exchange": "CASH", "trading_status": "TRADING"}, ("CASH",))
        assert not groww_mod._groww_row_indicates_open(
            {"segment": "CASH", "status": "CLOSED"}, ("CASH",))
        assert groww_mod._gf_or_none({"a": 0, "b": 5}, "a", "b") == 0.0
        assert groww_mod._gf_or_none({}, "a") is None
        assert dhan_mod._dhan_row_indicates_open(
            {"exchangeSegment": "NSE_EQ", "status": "OPEN"}, ("NSE_EQ",))
        assert dhan_mod._dhan_num_or_none(None, "", "7") == 7.0


# ── Kite ──────────────────────────────────────────────────────────────────


class TestKiteModifyOrder:
    def _broker(self):
        conn = MagicMock()
        conn.account = "ZG1"
        return KiteBroker(conn), conn

    def test_modify_is_throttled_and_filters_kwargs(self):
        b, conn = self._broker()
        kite = conn.get_kite_conn.return_value
        kite.modify_order.return_value = "OID"
        with patch("backend.brokers.adapters.kite._KITE_RATE_LIMITER") as rl:
            assert b.modify_order("OID", price=1.0, exchange="NSE") == "OID"
        rl.throttle.assert_called_once_with("orders")
        assert "exchange" not in kite.modify_order.call_args.kwargs

    def test_modify_wraps_sdk_exception_in_typed_error(self):
        from kiteconnect.exceptions import NetworkException, TokenException
        b, conn = self._broker()
        kite = conn.get_kite_conn.return_value
        kite.modify_order.side_effect = NetworkException("down")
        with patch("backend.brokers.adapters.kite._KITE_RATE_LIMITER"):
            with pytest.raises(BrokerNetworkError):
                b.modify_order("O", price=1.0)
            kite.modify_order.side_effect = TokenException("expired")
            with pytest.raises(BrokerAuthError):
                b.modify_order("O", price=1.0)

    def test_place_order_ceiling_via_shared_helper(self):
        b, _ = self._broker()
        with pytest.raises(AbsurdQtyError):
            b.place_order(exchange="MCX", quantity=51, tradingsymbol="G",
                          order_type="MARKET")

    def test_order_status_swallow_is_unchanged_and_documented(self):
        """order_status() deliberately keeps returning {} on any failure:
        the chase poll treats {} as 'no news, keep looping' and re-raising a
        typed auth error there would abort a chase with a live resting order
        (finalising an order whose broker fate is unknown)."""
        b, conn = self._broker()
        conn.get_kite_conn.return_value.order_history.side_effect = RuntimeError("x")
        assert b.order_status("1") == {}
