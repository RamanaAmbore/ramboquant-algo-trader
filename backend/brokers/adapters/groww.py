"""
Groww implementation of the `Broker` interface.

Wraps the official `growwapi.GrowwAPI` Python SDK. Auth + method
shapes follow the docs at https://groww.in/trade-api/docs/python-sdk
verbatim — every SDK call below corresponds 1:1 to an example in
those docs:

  * `GrowwAPI.get_access_token(api_key, secret=…)` — API-key flow
  * `GrowwAPI.get_access_token(api_key, totp=…)` — TOTP flow
  * `GrowwAPI(access_token)` — instantiate the client
  * `g.get_user_profile()`, `g.get_holdings_for_user()`,
    `g.get_positions_for_user()`, `g.get_available_margin_details()`
  * `g.get_quote(trading_symbol=, exchange=, segment=)` — single
  * `g.get_ohlc(exchange_trading_symbols=tuple, segment=)` — batch
  * `g.get_ltp(exchange_trading_symbols=tuple, segment=)` — batch
  * `g.get_historical_candles(…)` with `CANDLE_INTERVAL_*` constants
  * `g.place_order(…)`, `g.modify_order(…)`, `g.cancel_order(…)`

Constant *values* below (e.g. `"FNO"`, `"SL_M"`, `"1day"`) are taken
from the installed `growwapi` SDK so passing them via kwargs is
equivalent to passing `GrowwAPI.SEGMENT_FNO` / `ORDER_TYPE_STOP_LOSS_MARKET`
/ `CANDLE_INTERVAL_DAY` directly. Kept as bare strings to avoid an
SDK import at module load.

Response normalisation — Groww's REST shapes differ from Kite's. Each
helper translates Groww field names (`trading_symbol`, `avg_price`,
`ltp`, `order_status`, `groww_order_id`, …) into the Kite-shape
field names the rest of the codebase consumes.
"""

from __future__ import annotations

import functools
import ssl
import time as _time
import threading
import urllib3.exceptions
import requests.exceptions
from collections import defaultdict
from typing import Any, Callable

from backend.brokers.base import Broker, _validate_exchange_qty_multiple, check_qty_ceiling
from backend.brokers.adapters import _adapter_common as _ac
from backend.brokers.errors import (
    BrokerAuthError, BrokerRateLimitError, BrokerNetworkError, BrokerError,
    BrokerInputError, BrokerOrderError,
)
from backend.brokers.rate_limiter import TokenBucketLimiter
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.ssot_fetch import ssot_fetch
from backend.shared.helpers.recovery import recoverable
from backend.brokers.adapters.groww_symbols import (  # noqa: F401
    _EXCHANGE_TO_GROWW,
    _SEGMENT_TO_GROWW,
    _PRODUCT_TO_GROWW,
    _XCHG_TO_GROWW_MARKET_STATUS,
    _GROWW_OPEN_STATUS_STRINGS,
    _ORDER_TYPE_TO_GROWW,
    _INTERVAL_TO_GROWW,
    _groww_exchange_and_segment,
    _GROWW_STATUS_TO_KITE,
)
from backend.brokers.adapters.groww_normalizers import (  # noqa: F401
    _first,
    _groww_status_row_for_code,
    _extract_groww_status_rows,
    _groww_row_indicates_open,
    _groww_coerce_date,
    _groww_hist_candle_row,
    _groww_instrument_row,
    _groww_build_gtt_order_leg,
    _groww_margin_available,
    _groww_margin_utilised,
    _groww_order_row,
    _gi,
    _gf,
    _gf_native_or_none,
    _gf_or_none,
    _unwrap,
    _iter_rows,
    _holding_derive_pnl,
    _holding_derive_day_change,
    _holding_derive_day_change_pct,
    _normalise_holdings,
    _position_day_buy_value,
    _position_day_sell_value,
    _normalise_positions,
    _normalise_margins,
    _order_status,
    _normalise_orders,
    _normalise_quote_row,
)

logger = get_logger(__name__)

# Groww API rate limits — conservative estimate, update when Groww publishes official limits
_GROWW_RATE_LIMITER = TokenBucketLimiter({
    "orders": (5, 1.0),  # 5 calls/s for order operations (conservative)
    "data":   (5, 1.0),  # 5 calls/s for data fetch calls (conservative)
}, priority_groups=("orders", "data"))


def _groww_exc(e: Exception, status: int | None = None) -> BrokerError:
    """Wrap a Groww exception in the typed BrokerError hierarchy."""
    if status == 401:
        return BrokerAuthError(str(e), broker="groww", status=status)
    if status == 429:
        return BrokerRateLimitError(str(e), broker="groww", status=status)
    if status in (502, 503, 504):
        return BrokerNetworkError(str(e), broker="groww", status=status)
    if status in (400, 422):
        return BrokerInputError(str(e), broker="groww", status=status)
    return BrokerError(str(e), broker="groww", status=status)


# ── Auth-retry decorator ──────────────────────────────────────────────
#
# Mirrors Kite's `@retry_kite_conn` pattern but extended to the full
# Groww exception hierarchy:
#
#   Authentication (401) / Authorisation (403)
#     → evict token, re-mint via TOTP, retry ONCE.
#
#   RateLimit (429)
#     → exponential backoff: 1 / 2 / 4 / 8 s (capped at 30 s), up to
#       4 retries (5 total attempts). Do NOT re-mint — the token is valid.
#       Logs [GROWW-RATE-LIMIT] at WARN. After 4 retries, re-raises so
#       broker_apis records ok=False (amber health badge).
#
#   Timeout (504)
#     → retry ONCE with a fresh HTTP session (no re-mint). Logs
#       [GROWW-TIMEOUT] at WARN. After 1 retry, re-raises.
#
#   BadRequest (400) / NotFound (404) / other
#     → re-raise immediately — caller's bug, no retry.
#
# Resolved once at module load — moves the SDK lookup off the hot path.
# Empty tuples make isinstance() always False until growwapi is installed.

_GROWW_RATE_LIMIT_MAX_RETRIES: int = 4
_GROWW_RATE_LIMIT_BASE_SLEEP_S: float = 1.0
_GROWW_RATE_LIMIT_SLEEP_CAP_S: float = 30.0

try:
    from growwapi.groww.exceptions import (  # type: ignore[import-not-found]
        GrowwAPIAuthenticationException,
        GrowwAPIAuthorisationException,
        GrowwAPIException,
        GrowwAPIRateLimitException,
        GrowwAPITimeoutException,
    )
    # Split authentication (401, token bad) from authorisation (403, entitlement
    # denied) so inline catch blocks can handle each separately without a
    # string-name type check.
    _GROWW_AUTHN_EXC: tuple = (GrowwAPIAuthenticationException,)
    _GROWW_AUTHZ_EXC: tuple = (GrowwAPIAuthorisationException,)
    # Combined tuple kept for the decorator's single re-mint branch (both
    # 401 and 403 warrant a token refresh attempt).
    _GROWW_AUTH_EXC: tuple = (
        GrowwAPIAuthenticationException, GrowwAPIAuthorisationException,
    )
    _GROWW_RATE_EXC: tuple = (GrowwAPIRateLimitException,)
    _GROWW_TIMEOUT_EXC: tuple = (GrowwAPITimeoutException,)
    # Base class for every growwapi SDK exception (Authentication/
    # Authorisation/RateLimit/Timeout/BadRequest/NotFound/...). Every
    # subtype carries a `.code` string HTTP-status attribute (see
    # growwapi.groww.exceptions.GrowwAPIException.__init__) — used by
    # place_order's outer classification layer (see _groww_exc) to map
    # SDK exception subtypes NOT already retried by `_retry_groww_auth`
    # (e.g. BadRequest/NotFound) onto the typed BrokerError hierarchy.
    _GROWW_API_EXC: tuple = (GrowwAPIException,)
except ImportError:
    _GROWW_AUTHN_EXC = ()
    _GROWW_AUTHZ_EXC = ()
    _GROWW_AUTH_EXC = ()
    _GROWW_RATE_EXC = ()
    _GROWW_TIMEOUT_EXC = ()
    _GROWW_API_EXC = ()


def _retry_groww_auth(fn: Callable) -> Callable:
    """Wraps every GrowwBroker method with: (a) the per-account
    source-IP ContextVar bound for the duration of the SDK call so
    the patched `requests` module routes through a source-bound
    session (see `_install_groww_source_binding` in connections.py),
    and (b) structured retry handling for the full Groww exception
    hierarchy — auth re-mint, rate-limit backoff, timeout retry."""
    @functools.wraps(fn)
    def wrapper(self: "GrowwBroker", *args, **kwargs):
        from backend.brokers.connections import (
            _GROWW_SOURCE_IP_OVERRIDE,
        )
        ip = getattr(self._conn, "_source_ip", None)
        token = _GROWW_SOURCE_IP_OVERRIDE.set(ip) if ip else None
        try:
            # ── First attempt ─────────────────────────────────────
            try:
                return fn(self, *args, **kwargs)

            # Auth / Authorisation → re-mint once
            except _GROWW_AUTH_EXC as e:  # type: ignore[misc]
                logger.warning(
                    f"GrowwBroker.{fn.__name__} for {self.account!r} hit "
                    f"{type(e).__name__}: {e}. Evicting cached access token "
                    f"and re-minting via TOTP."
                )
                self._conn.refresh()
                return fn(self, *args, **kwargs)

            # RateLimit → exponential backoff up to 4 retries (5 total attempts)
            except _GROWW_RATE_EXC as e:  # type: ignore[misc]
                sleep_s = _GROWW_RATE_LIMIT_BASE_SLEEP_S
                for attempt in range(1, _GROWW_RATE_LIMIT_MAX_RETRIES + 1):
                    logger.warning(
                        f"[GROWW-RATE-LIMIT] GrowwBroker.{fn.__name__} for "
                        f"{self.account!r} — attempt {attempt}/"
                        f"{_GROWW_RATE_LIMIT_MAX_RETRIES}, "
                        f"sleeping {sleep_s:.0f}s: {e}"
                    )
                    _time.sleep(sleep_s)
                    sleep_s = min(sleep_s * 2, _GROWW_RATE_LIMIT_SLEEP_CAP_S)
                    try:
                        return fn(self, *args, **kwargs)
                    except _GROWW_RATE_EXC as e2:  # type: ignore[misc]
                        e = e2
                        if attempt == _GROWW_RATE_LIMIT_MAX_RETRIES:
                            raise
                    except Exception:
                        raise
                raise  # unreachable but satisfies type checker

            # Timeout → retry once with a fresh HTTP session
            except _GROWW_TIMEOUT_EXC as e:  # type: ignore[misc]
                logger.warning(
                    f"[GROWW-TIMEOUT] GrowwBroker.{fn.__name__} for "
                    f"{self.account!r} timed out — retrying once: {e}"
                )
                try:
                    self._conn.refresh()
                except Exception:
                    pass  # refresh_session is best-effort; proceed regardless
                return fn(self, *args, **kwargs)

            # SSL EOF → retry once after a short pause.
            # requests.exceptions.SSLError wraps urllib3's MaxRetryError when
            # the growwapi SDK's module-level requests calls exhaust urllib3's
            # internal retries — it is NOT a subclass of ssl.SSLError or
            # urllib3.exceptions.SSLError, so it must be listed explicitly.
            except (ssl.SSLError, urllib3.exceptions.SSLError,
                    requests.exceptions.SSLError) as ssl_err:
                logger.warning(
                    f"[GROWW-SSL] SSL EOF on {fn.__name__} for {self.account!r}; "
                    f"retrying after 2s: {ssl_err}"
                )
                _time.sleep(2)
                return fn(self, *args, **kwargs)

        finally:
            if token is not None:
                _GROWW_SOURCE_IP_OVERRIDE.reset(token)
    return wrapper


# ── Entitlement-denied counter ────────────────────────────────────────
#
# Tracks Groww "Access forbidden" (GrowwAPIAuthorisationException) hits
# on quote/ltp paths that indicate the account lacks a market-data
# entitlement for a particular segment — distinct from a bad token.
#
# Shape: {account: {segment: count}}
# Thread-safe via _ENTITLEMENT_LOCK.
# Exposed via GET /api/admin/broker-health in the per-account `extra`
# field. Process restart clears counts (in-memory only).

_entitlement_denied: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
_ENTITLEMENT_LOCK = threading.Lock()


def record_entitlement_denied(account: str, segment: str) -> None:
    """Increment the per-account/segment entitlement-denied counter."""
    with _ENTITLEMENT_LOCK:
        _entitlement_denied[account][segment] += 1


def get_entitlement_denied_snapshot() -> dict[str, dict[str, int]]:
    """Return a deepcopy-safe snapshot of the current denied counters."""
    with _ENTITLEMENT_LOCK:
        return {
            acct: dict(segs)
            for acct, segs in _entitlement_denied.items()
        }



# Set of Groww accounts whose raw margin response keys have been logged.
# Paired with the one-time INFO log in margins() to confirm field names
# against Groww's incomplete SDK documentation. Resets on process restart.
_GROWW_MARGINS_LOGGED: set[str] = set()








class GrowwBroker(Broker):
    """Groww adapter. See module docstring for the auth + normalisation
    contract."""

    def __init__(self, conn: "GrowwConnection") -> None:  # type: ignore[name-defined]
        super().__init__()
        self._conn = conn
        # order_id -> Groww segment. Populated the first time order_status()
        # resolves a given order_id via a full orders() scan; reused on every
        # later poll of the SAME order_id so the chase loop's repeated status
        # checks (every ~few seconds, same order_id) hit the targeted
        # single-order endpoint instead of re-fetching the whole day book
        # every tick. Best-effort only — a stale/missing entry just falls
        # back to the cold path. Process-local, not persisted.
        self._order_segment_cache: dict[str, str] = {}

    # ── Identity + escape hatch ───────────────────────────────────────

    @property
    def account(self) -> str:
        return self._conn.account

    @property
    def broker_id(self) -> str:
        return "groww"

    @property
    def groww(self):
        """Underlying `GrowwAPI` SDK handle. Escape hatch for SDK
        features not lifted into the Broker ABC."""
        return self._conn.get_groww_conn()

    # ── Account state ─────────────────────────────────────────────────

    @_retry_groww_auth
    def profile(self) -> dict:
        try:
            prof = self.groww.get_user_profile()
            data = prof.get("data") if isinstance(prof, dict) else None
            if not isinstance(data, dict):
                data = prof if isinstance(prof, dict) else {}
            return {
                "user_id":   data.get("user_id")   or data.get("userId")   or "",
                "user_name": data.get("user_name") or data.get("name")     or "Groww user",
                "email":     data.get("email")     or "",
                "broker":    "GROWW",
                "data":      data,
            }
        except Exception as e:
            raise RuntimeError(f"Groww auth check failed: {e}") from e

    @_retry_groww_auth
    @recoverable("groww.holdings", attempts=2, backoff_s=0.5,
                 retry_on=(ConnectionError, TimeoutError))
    def holdings(self) -> list[dict]:
        resp = self.groww.get_holdings_for_user()
        return _normalise_holdings(resp)

    @_retry_groww_auth
    @recoverable("groww.positions", attempts=2, backoff_s=0.5,
                 retry_on=(ConnectionError, TimeoutError))
    def positions(self) -> dict:
        resp = self.groww.get_positions_for_user()
        return _normalise_positions(resp)

    @_retry_groww_auth
    @recoverable("groww.margins", attempts=2, backoff_s=0.5,
                 retry_on=(ConnectionError, TimeoutError))
    def margins(self, segment: str | None = None) -> dict:
        resp = self.groww.get_available_margin_details()
        # Audit cycle 8 — one-time INFO log of the raw Groww margin
        # response keys per account, mirroring the Dhan adapter pattern.
        # Confirms which of the optimistically-mapped fields
        # (realised_pnl, option_premium, etc.) actually arrive.
        _ac.log_raw_keys_once(
            _GROWW_MARGINS_LOGGED, self.account, "Groww", resp, logger)
        return _normalise_margins(resp, segment)

    # Confirmed via growwapi 1.5.0 source (`GrowwAPI.get_order_list`):
    # the outgoing request only includes a `page` query param when
    # `segment` is ALSO passed (`params = {"segment": segment, "page":
    # page} if segment else {}`) — `page_size` is accepted by the
    # Python method's own signature but is NEVER put into `params` at
    # all, so passing a larger `page_size` is a complete no-op against
    # the real API. A bare `get_order_list()` call therefore always
    # returns just the server's own undocumented first-page default
    # (assumed 25 per Groww's docs) with no way to ask for more without
    # supplying `segment` too. Loop every known segment explicitly (the
    # only way to get `page` transmitted at all) and page within each
    # until a genuinely empty page comes back — not a size heuristic,
    # since the true per-page size isn't confirmable from the SDK.
    _GROWW_ORDER_LIST_SEGMENTS: tuple[str, ...] = ("CASH", "FNO", "COMMODITY", "CURRENCY")
    # Safety cap against a pathological/looping API response — 50 pages
    # per segment is comfortably above any realistic single-day order
    # count for one account/segment.
    _GROWW_ORDER_LIST_MAX_PAGES: int = 50

    @_retry_groww_auth
    @recoverable("groww.orders", attempts=2, backoff_s=0.5,
                 retry_on=(ConnectionError, TimeoutError))
    def orders(self) -> list[dict]:
        """Fetch the FULL day order book across every segment, paginated.

        Pre-fix: `get_order_list()` called with no args silently
        returned only the first ~25 orders of the day (see class-level
        comment above for the confirmed SDK-level cause). Order #26+
        then vanished from every caller of `orders()` — most visibly
        `_resolve_exchange_from_order` raising ValueError for those
        orders (`actions_live.py:554,603`). Chase itself passes
        `exchange` directly to `modify_order`/`cancel_order` so it was
        unaffected; this fix is for every OTHER caller that relies on
        `orders()` seeing the whole book (order_status's cold path,
        admin reconcile, etc.)."""
        rows: list[dict] = []
        completed = 0
        last_exc: Exception | None = None
        for seg in self._GROWW_ORDER_LIST_SEGMENTS:
            seg_ok = False
            for page in range(self._GROWW_ORDER_LIST_MAX_PAGES):
                _GROWW_RATE_LIMITER.throttle("data")
                try:
                    resp = self.groww.get_order_list(page=page, segment=seg)
                    page_rows = _iter_rows(_unwrap(resp), "order_list", "orders")
                # Auth / rate-limit / timeout are NOT per-segment problems:
                # re-raise so @_retry_groww_auth can re-mint the token or back
                # off. Swallowing them made a dead session look like an empty
                # book, and the open-order watchdog then marked live rows UNFILLED.
                except _GROWW_AUTHN_EXC:  # type: ignore[misc]
                    raise
                except _GROWW_RATE_EXC:  # type: ignore[misc]
                    raise
                except _GROWW_TIMEOUT_EXC:  # type: ignore[misc]
                    raise
                # Entitlement denied on this segment (403): skip the segment and
                # record it, mirroring _ltp_fetch_segment.
                except _GROWW_AUTHZ_EXC as _e:  # type: ignore[misc]
                    logger.info(
                        f"[GROWW-ENTITLEMENT] GrowwBroker.orders() for "
                        f"{self.account!r}: Access forbidden on segment={seg!r}: {_e}"
                    )
                    record_entitlement_denied(self.account, seg)
                    last_exc = _e
                    break
                except Exception as _e:
                    # Segment not enabled for this account (e.g. CURRENCY/CDS):
                    # the SDK rejects it with "Invalid segment ...". Skip just this
                    # segment so the others still load; record it as entitlement-denied.
                    logger.warning(
                        f"GrowwBroker.orders() for {self.account!r} "
                        f"segment={seg!r} page={page}: {_e}"
                    )
                    if "invalid segment" in str(_e).lower():
                        record_entitlement_denied(self.account, seg)
                    last_exc = _e
                    break
                if not page_rows:
                    seg_ok = True
                    break
                rows.extend(page_rows)
            else:
                # Page cap reached — rows gathered so far are a complete read.
                seg_ok = True
            if seg_ok:
                completed += 1
        if completed == 0:
            # Every segment failed: this is not an empty book, so do not
            # pretend it is. Raise so callers see the failure.
            raise RuntimeError(
                f"GrowwBroker.orders() for {self.account!r}: no segment "
                f"succeeded; last error: {last_exc}"
            ) from last_exc
        return _normalise_orders(rows)

    def _resolve_order_row(self, order_id: str) -> dict:
        """Look up an open/recent order's full Kite-shape row via
        self.orders(). Used whenever a caller omits exchange/quantity/
        order_type (price-only modify, or order_status's cold path).
        Returns {} when not found. Any failure degrades to {} rather
        than raising — callers treat an empty row as "unresolvable"."""
        try:
            for o in self.orders():
                if str(o.get("order_id", "")) == str(order_id):
                    return o
        except Exception as _e:
            logger.debug(f"GrowwBroker._resolve_order_row({order_id}): {_e}")
        return {}

    @_retry_groww_auth
    def order_status(self, order_id: str) -> dict:
        """Audit fix (M-1, re-fixed — 2026-10 audit) — per-id status
        endpoint.

        Pre-fix (M-1) this called `get_order_detail(str(order_id))`
        with a single positional argument. The real growwapi 1.5.0
        `get_order_detail(self, segment, groww_order_id, timeout=None)`
        signature requires `segment` as well — every call raised
        "missing a required argument: 'groww_order_id'" (confirmed via
        `inspect.signature(GrowwAPI.get_order_detail).bind(...)` against
        the installed SDK), silently swallowed by the broad `except`
        below at debug level. Chase therefore never saw a Groww fill
        via this path; `cancel_confirmed` stayed False forever, so
        every Groww cancel-and-replace aborted with a CRITICAL alert.
        Compounding bug: even with a correct call, `get_order_detail`
        returns the single order's fields as a flat dict (no `data`
        wrapper, no `order_list`/`orders` list key — confirmed via
        `GrowwAPI._parse_response` source, which already unwraps
        `payload`) — routing that through list-shaped `_normalise_orders`
        (`_iter_rows` finds no list under either candidate key) always
        returned `[]`.

        Fix: `order_status` needs a `segment`, which this method's
        signature doesn't carry and which Groww has no "any segment"
        lookup for. Resolve it ONCE per order_id via a single
        `self.orders()` scan (same cost as the ABC default fallback —
        see `base.Broker.order_status`), cache it on `self`, and reuse
        the cached segment for every subsequent poll of the SAME
        order_id via the real targeted endpoint — the realistic chase
        access pattern polls the same order_id every ~few seconds, so
        this still delivers the intended single-order-endpoint win
        after the first poll. The single-order response is normalised
        directly via `_groww_order_row` (bypassing the list-only
        `_normalise_orders`), fixing the second half of the bug."""
        cached_seg = self._order_segment_cache.get(str(order_id))
        if cached_seg is None:
            row = self._resolve_order_row(order_id)
            if not row:
                return {}
            exch = str(row.get("exchange") or "")
            try:
                _, seg = _groww_exchange_and_segment(exch)
                if seg:
                    self._order_segment_cache[str(order_id)] = seg
            except ValueError:
                pass
            return row
        sdk = self.groww
        get_detail = getattr(sdk, "get_order_detail", None)
        if get_detail is None:
            return super().order_status(order_id)
        try:
            resp = get_detail(segment=cached_seg, groww_order_id=str(order_id))
        except Exception as e:
            logger.debug(f"GrowwBroker.order_status({order_id}) failed: {e}")
            # Stale cache entry (e.g. order aged out) — drop it so the
            # next poll re-resolves via the cold path instead of
            # repeatedly failing against a bad cached segment.
            self._order_segment_cache.pop(str(order_id), None)
            return {}
        data = _unwrap(resp)
        if not isinstance(data, dict) or not data:
            return {}
        return _groww_order_row(data)

    def trades(self) -> list[dict]:
        """Groww exposes per-order trade lookup (`get_trade_list_for_order`)
        but no day-wide trade book endpoint. Stub returns [] so callers
        that aggregate trades across accounts (daily snapshot) skip
        Groww cleanly until per-order rollup ships."""
        logger.debug(f"GrowwBroker.trades(): day-wide trade book unavailable; "
                     f"returning []. Use get_trade_list_for_order(order_id) "
                     f"for per-order detail.")
        return []

    # ── Market data ───────────────────────────────────────────────────

    @_retry_groww_auth
    def _ltp_fetch_segment(self, seg: str, keys: list[str], out: dict) -> None:
        """Fetch LTP for one segment and populate `out` with Kite-shape entries."""
        try:
            _GROWW_RATE_LIMITER.throttle("data")
            resp = self.groww.get_ltp(tuple(keys), segment=seg)
            data = resp.get("data") if isinstance(resp, dict) else {}
            if isinstance(data, dict):
                for k, v in data.items():
                    out[k.replace("_", ":", 1)] = {"last_price": float(v or 0)}
        except _GROWW_AUTHN_EXC:  # type: ignore[misc]
            raise
        except _GROWW_AUTHZ_EXC as e:  # type: ignore[misc]
            logger.info(
                f"[GROWW-ENTITLEMENT] GrowwBroker.ltp for {self.account!r}: "
                f"Access forbidden on segment={seg!r}: {e}"
            )
            record_entitlement_denied(self.account, seg)
        except Exception as e:
            logger.debug(f"Groww ltp segment={seg}: {e}")

    # No @recoverable: `_ltp_fetch_segment` swallows every non-auth failure
    # (so one bad segment never blanks the others), meaning a retry
    # decorator on this method could never fire.
    def ltp(self, symbols: list[str]) -> dict:
        """Groww's `get_ltp` wants a Tuple of `"EXCHANGE_TRADINGSYMBOL"` keys
        plus a segment. The codebase passes Kite-style `"NSE:RELIANCE"`
        strings. Translate inline so PriceBroker can fail over without
        an instruments-cache lookup."""
        if not symbols:
            return {}
        by_seg: dict[str, list[str]] = {}
        for sym in symbols:
            if ":" not in sym:
                continue
            exch, ts = sym.split(":", 1)
            try:
                _, seg = _groww_exchange_and_segment(exch)
            except ValueError:
                continue
            by_seg.setdefault(seg, []).append(f"{exch}_{ts}")
        out: dict[str, dict] = {}
        for seg, keys in by_seg.items():
            self._ltp_fetch_segment(seg, keys, out)
        return out

    @_retry_groww_auth
    @recoverable("groww.quote", attempts=2, backoff_s=0.5,
                 retry_on=(ConnectionError, TimeoutError))
    def quote(self, symbols: list[str]) -> dict:
        """Two-tier quote fetch:
          * **Single symbol** — call `get_quote(trading_symbol, exchange,
            segment)` for the full Kite-shape row (depth + OI + Greeks).
          * **Batch** (>1 symbol) — call `get_ohlc(exchange_trading_symbols,
            segment)` once per segment (Groww supports up to 50 keys
            per call, much faster than looping `get_quote`).
        Both paths return the same `{"NSE:RELIANCE": {...}}` shape so
        callers don't branch on batch size."""
        if not symbols:
            return {}
        if len(symbols) == 1:
            return self._quote_single(symbols[0])
        return self._quote_batch_ohlc(symbols)

    def _quote_single(self, sym: str) -> dict:
        """Single-symbol path — richer payload via `get_quote`."""
        if ":" not in sym:
            return {}
        out: dict[str, dict] = {}
        try:
            exch, ts = sym.split(":", 1)
            _, seg = _groww_exchange_and_segment(exch)
            resp = self.groww.get_quote(trading_symbol=ts, exchange=exch,
                                        segment=seg)
            data = resp.get("data") if isinstance(resp, dict) else {}
            if isinstance(data, dict):
                out[sym] = _normalise_quote_row(data)
        except _GROWW_AUTHN_EXC:  # type: ignore[misc]
            # Authentication (401) after decorator re-mint — still failing.
            # Re-raise so broker_apis records ok=False.
            raise
        except _GROWW_AUTHZ_EXC as e:  # type: ignore[misc]
            # Authorisation (403) = partial-entitlement; log at INFO and
            # count only the specific segment that was denied.
            exch_part = sym.split(":", 1)[0] if ":" in sym else sym
            try:
                _, seg = _groww_exchange_and_segment(exch_part)
            except ValueError:
                seg = exch_part
            logger.info(
                f"[GROWW-ENTITLEMENT] GrowwBroker._quote_single {sym!r} "
                f"for {self.account!r}: Access forbidden (seg={seg}): {e}"
            )
            record_entitlement_denied(self.account, seg)
        except Exception as e:
            logger.debug(f"GrowwBroker._quote_single skipping {sym}: {e}")
        return out

    def _ohlc_fetch_segment(
        self, seg: str, kite_keys: list[str], groww_keys: tuple, out: dict
    ) -> None:
        """Fetch OHLC for one segment and populate `out` with Kite-shape entries."""
        try:
            _GROWW_RATE_LIMITER.throttle("data")
            resp = self.groww.get_ohlc(exchange_trading_symbols=groww_keys, segment=seg)
            data = resp.get("data") if isinstance(resp, dict) else resp
            if not isinstance(data, dict):
                return
            for kite_key, gk in zip(kite_keys, groww_keys):
                row = data.get(gk) or {}
                if isinstance(row, dict):
                    out[kite_key] = _normalise_quote_row(row)
        except _GROWW_AUTHN_EXC:  # type: ignore[misc]
            raise
        except _GROWW_AUTHZ_EXC as e:  # type: ignore[misc]
            logger.info(
                f"[GROWW-ENTITLEMENT] GrowwBroker._quote_batch_ohlc "
                f"for {self.account!r} segment={seg}: Access forbidden: {e}"
            )
            record_entitlement_denied(self.account, seg)
        except Exception as e:
            logger.debug(f"GrowwBroker._quote_batch_ohlc segment={seg}: {e}")

    def _quote_batch_ohlc(self, symbols: list[str]) -> dict:
        """Batch path — one `get_ohlc(exchange_trading_symbols=tuple,
        segment=…)` call per segment. Output preserves Kite's quote-row
        shape (`last_price`, `ohlc.*`, `volume`, …) but omits depth and
        OI — callers needing those use `_quote_single` instead."""
        by_seg: dict[str, list[tuple[str, str]]] = {}
        for sym in symbols:
            if ":" not in sym:
                continue
            exch, ts = sym.split(":", 1)
            try:
                _, seg = _groww_exchange_and_segment(exch)
            except ValueError:
                continue
            by_seg.setdefault(seg, []).append((sym, f"{exch}_{ts}"))
        out: dict[str, dict] = {}
        for seg, pairs in by_seg.items():
            self._ohlc_fetch_segment(
                seg, [p[0] for p in pairs], tuple(p[1] for p in pairs), out
            )
        return out

    @ssot_fetch(mode="coalesce", key=lambda self, *a, **kw: f"groww_instruments_{self.account}_{(a[0] if a else kw.get('exchange')) or 'all'}")
    @_retry_groww_auth
    def instruments(self, exchange: str | None = None) -> list[dict]:
        """Groww's `get_all_instruments()` returns the master CSV as a
        list. Field names are close to Kite's but not identical — map
        the columns the codebase reads off this list."""
        resp = self.groww.get_all_instruments()
        rows = resp if isinstance(resp, list) else resp.get("data", []) \
            if isinstance(resp, dict) else []
        return [
            _groww_instrument_row(r)
            for r in rows
            if not (exchange and r.get("exchange") != exchange)
        ]

    @_retry_groww_auth
    def historical_data(
        self,
        instrument_token: int,
        from_date: Any,
        to_date: Any,
        interval: str = "day",
        *,
        trading_symbol: str | None = None,
        exchange: str | None = None,
        segment: str | None = None,
    ) -> list[dict]:
        """Groww's `get_historical_candles` is keyed by trading_symbol /
        exchange / segment, not by instrument_token. Callers wiring this
        path must pass `trading_symbol`, `exchange` (and optionally
        `segment`); otherwise the call short-circuits since Groww has
        no token→symbol lookup parallel to Kite's. Date params accept
        ISO strings (`"YYYY-MM-DD HH:MM:SS"`) or `datetime` objects;
        we coerce to Groww's expected format below.

        Returns a list of Kite-shape candle dicts:
            [{"date": …, "open": …, "high": …, "low": …,
              "close": …, "volume": …}, …]
        """
        if not trading_symbol or not exchange:
            # PriceBroker / get_historical_brokers call this signature
            # by position with just an instrument_token — Groww has no
            # token→symbol lookup parallel to Kite's. Return empty
            # bars silently so the fallback chain walks to the next
            # adapter without raising. Earlier this raised ValueError,
            # generating WARNING-level log spam every time a quote /
            # historical lookup went through the failover chain.
            logger.debug(
                f"GrowwBroker.historical_data: no trading_symbol/exchange "
                f"provided (token={instrument_token}) — returning [] for PriceBroker fallback"
            )
            return []
        ex, seg = _groww_exchange_and_segment(exchange)
        seg = segment or seg
        groww_interval = _INTERVAL_TO_GROWW.get(interval.lower())
        if not groww_interval:
            raise ValueError(
                f"Unknown candle interval {interval!r}. Supported: "
                f"{sorted(set(_INTERVAL_TO_GROWW.values()))}"
            )
        resp = self.groww.get_historical_candles(
            trading_symbol=trading_symbol,
            exchange=ex,
            segment=seg,
            start_time=_groww_coerce_date(from_date),
            end_time=_groww_coerce_date(to_date),
            interval=groww_interval,
        )
        data = resp.get("data") if isinstance(resp, dict) else resp
        # Two shapes documented: `{"candles": [[ts,o,h,l,c,v], …]}` or
        # `[[ts,o,h,l,c,v], …]`. Tolerate both.
        candles: list = []
        if isinstance(data, dict):
            candles = data.get("candles", [])
        elif isinstance(data, list):
            candles = data
        return [row_d for row in candles
                if (row_d := _groww_hist_candle_row(row)) is not None]

    def holidays(self, exchange: str) -> set[str]:
        """Groww doesn't publish a holidays endpoint. Empty set so
        PriceBroker falls over to Kite without an exception trace."""
        return set()

    @_retry_groww_auth
    def market_status(self, exchange: str) -> bool | None:
        """Probe Groww's market-status endpoint for `exchange`.
        Returns True / False / None per the Broker ABC contract.
        SDK support is uncertain across versions — probe known
        method names and gracefully None on miss.

        Maps our exchange codes (NSE / BSE / NFO / BFO / MCX / CDS)
        to Groww's segment vocabulary. Same shape semantics as Dhan:
        ANY mapped segment reporting active means the exchange is
        open."""
        return _ac.market_status_from_response(
            self._call_market_status_sdk(exchange), exchange,
            _XCHG_TO_GROWW_MARKET_STATUS,
            _extract_groww_status_rows, _groww_row_indicates_open)

    def _call_market_status_sdk(self, exchange: str) -> Any | None:
        """Discover the SDK method + invoke; returns raw response or None on miss/failure."""
        return _ac.call_market_status_sdk(
            self.groww, self.groww,
            ("get_market_status", "market_status", "get_exchange_status"),
            logger, f"GrowwBroker.market_status({exchange})")

    # ── Order entry ───────────────────────────────────────────────────

    @_retry_groww_auth
    def basket_order_margins(self, orders: list[dict]) -> list[dict]:
        """Groww exposes per-order margin via `get_order_margin_details`;
        no batch endpoint that breaks a multi-order response down per leg
        (confirmed from the real `OrderMarginResponse` schema: one flat
        `total_requirement`/`span_margin_required`/`exposure_margin_required`
        payload for however many orders you submit in one call — not a
        list). To keep a genuine per-leg breakdown, call it once per order
        with a single-element `orders` list each time. Loop and return a
        list of FLAT per-order dicts (`{"total", "var", "exposure",
        "available", "raw"}`) — NOT Kite's nested shape (Kite nests the
        rupee total under `entry["final"]["total"]` / `entry["initial"]
        ["total"]`; this carries `total` at the top level instead).
        `_preflight_leg_required` (actions_preflight.py) reads both shapes.

        2026-10-20: the real installed SDK's `get_order_margin_details`
        signature is `(segment: str, orders: list[dict], timeout=None)` —
        a batch call taking `segment` as a top-level kwarg and the per-
        order fields (`trading_symbol`, `transaction_type`, `quantity`,
        `price`, `order_type`, `product`, `exchange`) inside each dict in
        `orders`. The prior per-order-kwargs call (`trading_symbol=...,
        exchange=..., segment=...` etc. passed directly) does not match
        this signature at all and raised `TypeError` on every real call —
        confirmed live via the `[MARGIN-RAW-GROWW]`/`[MARGIN-RAW-API]`
        diagnostic logs, meaning Groww's margin gate has never actually
        computed a real number. `GrowwAPI._parse_response` already
        unwraps the response's `payload` key (or returns the raw map if
        there is no `payload` key), so `resp` here IS the payload dict
        directly — do not look for a nested "data"/"payload" key again.
        This endpoint's response carries no available-balance field (that
        lives on the separate `margins/detail/user` endpoint, which
        `margins()` above already reads) — `available` is left `None`
        here; it is not consumed by the real shortfall decision anyway
        (`_preflight_resolve_available_margin` in actions_preflight.py
        reads availability from `broker.margins()`, a wholly separate
        call, never from this per-leg dict's `available` key)."""
        # A failing order yields `total: None` (never 0.0) plus the error
        # text so the preflight keyword fallback can still classify it.
        return _ac.margins_per_order(
            orders, self._margin_for_order, logger, "GrowwBroker")

    def _margin_for_order(self, o: dict) -> dict:
        """One-order margin call; returns the FLAT per-order dict. Raises on
        failure (the shared loop turns that into an error row)."""
        exch = o.get("exchange", "")
        ex, seg = _groww_exchange_and_segment(exch)
        resp = self.groww.get_order_margin_details(
            segment=seg,
            orders=[{
                "trading_symbol": o.get("tradingsymbol", ""),
                "transaction_type": o.get("transaction_type", "BUY"),
                "quantity": int(o.get("quantity", 0)),
                "price": float(o.get("price") or 0),
                "order_type": _ORDER_TYPE_TO_GROWW.get(
                    o.get("order_type", "MARKET"), "MARKET"),
                "product": _PRODUCT_TO_GROWW.get(
                    o.get("product", "MIS"), "MIS"),
                "exchange": ex,
            }],
        )
        data = resp if isinstance(resp, dict) else {}
        # 2026-10 margin-gate activation fix (item 4/5) — TEMPORARY
        # raw-shape diagnostic, requested by the live-verification
        # step before the Dhan/Groww margin gate can be enforced
        # for real. Keep in place until the orchestrator confirms
        # the field names + units from a real dev-deploy call and
        # explicitly asks for removal/downgrade. In conn-service
        # (cutover) mode this call runs INSIDE the conn_service
        # process, so this line lands in the conn_service log, not
        # ramboq_api's.
        logger.info(f"[MARGIN-RAW-GROWW] {self.account} raw "
                    f"get_order_margin_details response: {data!r}")
        # Missing-vs-zero fix (item 5): `_gf_or_none` returns None
        # (not a coerced 0.0) when the field is genuinely absent —
        # a field-name drift or Groww-side schema change must
        # surface as "unknown", never as a silently-wrong "zero
        # margin needed". `_preflight_leg_required`
        # (actions_preflight.py) now reads this flat top-level
        # `total` key directly (item 4 — it previously only
        # checked Kite's nested final/initial shape, so this value
        # was NEVER read at all, regardless of what it held).
        # `total_requirement` is confirmed directly from Groww's
        # published OpenAPI schema (two independent sources
        # agree); `span`/`exposure` field names are corroborated
        # but less certain — `_gf_or_none`'s multi-key fallback
        # covers both candidate spellings seen in the docs, and
        # neither feeds the real gating decision (display/
        # diagnostics only), so a miss there is cosmetic, not a
        # safety gap.
        return {
            "total":    _gf_or_none(data, "total_requirement"),
            "var":      _gf_or_none(data, "span_margin_required", "span_required"),
            "exposure": _gf_or_none(data, "exposure_margin_required", "exposure_required"),
            "available": {"cash": None},
            "raw":      resp,
        }

    def place_order(self, *, intent: str | None = None, **kwargs: Any) -> str:
        """Place a live order via the Groww SDK. Returns Groww's order id.

        Thin outer layer over `_place_order_impl` (the `@_retry_groww_auth`
        -decorated body that owns the actual SDK call plus auth re-mint /
        rate-limit backoff / timeout retry). This layer's only job is to
        classify whatever exception finally leaves `_place_order_impl`
        — after retries are exhausted, or that was never retryable at
        all (e.g. a 400/404) — into the typed `BrokerError` hierarchy,
        so chase.py's `_ch_is_recoverable_error()` isinstance-based
        recoverable/non-recoverable classification sees a real type
        instead of a raw growwapi SDK exception (2026-10 fix — mirrors
        the Kite `_kite_exc`/Dhan typed-error-preservation pattern).

        Deliberately narrow: catches ONLY `GrowwAPIException` subtypes
        (`_GROWW_API_EXC`) and SSL errors. The AMO `NotImplementedError`
        and the exchange/segment-resolution `ValueError` raised inside
        `_place_order_impl` before the SDK call must pass through
        unconverted — chase must never retry an unsupported AMO order
        or a bad exchange as if it were a transient broker failure.
        """
        try:
            return self._place_order_impl(intent=intent, **kwargs)
        except _GROWW_API_EXC as e:  # type: ignore[misc]
            # Every GrowwAPIException subtype (Authentication/
            # Authorisation/RateLimit/Timeout/BadRequest/NotFound/...)
            # carries a `.code` string HTTP-status (see growwapi's own
            # `GrowwAPIException.__init__`) — reuse the EXISTING
            # status-based mapping helper (`_groww_exc`, previously
            # defined but never called) instead of duplicating the
            # dict-response rejection mapping below.
            code = getattr(e, "code", None)
            status = int(code) if code is not None and str(code).isdigit() else None
            raise _groww_exc(e, status=status) from e
        except (ssl.SSLError, urllib3.exceptions.SSLError,
                requests.exceptions.SSLError) as e:
            raise BrokerNetworkError(str(e), broker="groww") from e

    @_retry_groww_auth
    def _place_order_impl(self, *, intent: str | None = None, **kwargs: Any) -> str:
        # Audit fix (M-3) — `variety` is Kite-semantic. AMO needs
        # explicit Groww-side handling that isn't wired today; raise
        # so the operator knows the request isn't honored instead of
        # silently landing AMO orders as regular-hours.
        # `intent` is a RamboQuant-level hint; not forwarded to Groww SDK
        # (read here for the absurd-qty ceiling only).
        _is_close = (intent or "").lower() == "close"
        _ac.refuse_amo(kwargs, "Groww")
        ex, seg = _groww_exchange_and_segment(kwargs.get("exchange", ""))
        _qty = _ac.require_positive_qty(kwargs.get("quantity"), "Groww")
        # Groww sends CONTRACTS on the wire (MCX included), so the 50-lot
        # commodity ceiling only applies when the caller supplied lot_size.
        check_qty_ceiling(
            str(kwargs.get("exchange") or "").upper(), _qty,
            str(kwargs.get("tradingsymbol") or ""), _is_close,
            lot_size=int(kwargs.get("lot_size") or 0), qty_unit="contracts",
            label="GROWW",
        )
        # Fail closed (audit P0-3, 2026-12-15): a missing or unmapped
        # order_type/product used to silently become MARKET / MIS — an
        # unintended market order or intraday product on live money. Every
        # in-repo caller passes both; refuse (non-retryable) otherwise.
        _otype = _ORDER_TYPE_TO_GROWW.get(kwargs.get("order_type"))
        _prod = _PRODUCT_TO_GROWW.get(kwargs.get("product"))
        if _otype is None or _prod is None:
            raise BrokerInputError(
                f"Groww place_order: order_type={kwargs.get('order_type')!r} / "
                f"product={kwargs.get('product')!r} missing or unsupported; "
                f"refusing to default. No broker call made.",
                broker="groww")
        _GROWW_RATE_LIMITER.throttle("orders")
        try:
            resp = self.groww.place_order(
                validity=kwargs.get("validity", "DAY"),
                exchange=ex,
                order_type=_otype,
                product=_prod,
                quantity=_qty,
                segment=seg,
                trading_symbol=kwargs.get("tradingsymbol", ""),
                transaction_type=kwargs.get("transaction_type", "BUY"),
                price=float(kwargs.get("price") or 0),
                trigger_price=(float(kwargs.get("trigger_price"))
                               if kwargs.get("trigger_price") else None),
            )
        except BrokerError:
            # Already a typed BrokerError (e.g. surfaced from a lower
            # layer) — re-raise as-is. Re-wrapping here would destroy
            # the real type and break chase.py's isinstance-based
            # recoverable/non-recoverable classification (see
            # chase.py:_ch_is_recoverable_error). Mirrors Dhan's
            # identical pattern (dhan.py:DhanBroker.place_order).
            raise
        except (_GROWW_API_EXC + (ssl.SSLError, urllib3.exceptions.SSLError,
                                   requests.exceptions.SSLError)) as e:  # type: ignore[misc]
            # Known growwapi SDK exception types that `@_retry_groww_auth`
            # (decorating this method) already retries — auth re-mint,
            # rate-limit backoff, timeout retry, SSL-EOF retry. Re-raise
            # UNCHANGED so the decorator's own except clauses (matched by
            # exact SDK exception type) see the real type on every
            # attempt; converting here would stop them from ever
            # matching, silently disabling retry on the very first
            # attempt. The outer `place_order()` wrapper classifies
            # whatever (if anything) survives retry exhaustion.
            raise
        except Exception as e:
            # Genuinely unclassifiable exception (network error, SDK
            # internal bug, etc.) — same documented "unknown failure,
            # treat as transient/network-shaped" fallback Kite/Dhan use.
            raise BrokerNetworkError(str(e), broker="groww") from e
        data = resp.get("data") if isinstance(resp, dict) else {}
        order_id = (data.get("groww_order_id") or data.get("order_id")
                    if isinstance(data, dict) else None)
        if not order_id:
            msg = resp.get("message", str(resp)) if isinstance(resp, dict) else str(resp)
            if isinstance(resp, dict) and resp.get("httpStatus") in (400, 422):
                raise BrokerInputError(msg, broker="groww")
            raise BrokerOrderError(msg, broker="groww")
        return str(order_id)

    def _resolve_exchange_from_order(self, order_id: str) -> str:
        """Look up an open order's exchange via self.orders() when the
        caller did not supply it.  Returns an empty string when not found
        so callers can raise a clear error rather than routing to a wrong
        segment silently. Thin wrapper over `_resolve_order_row` (shared
        with `order_status`'s cold path and `modify_order`'s price-only
        quantity/order_type resolution) so there's one scan helper, not
        three copies."""
        return str(self._resolve_order_row(order_id).get("exchange", ""))

    @_retry_groww_auth
    def modify_order(self, order_id: str, **kwargs: Any) -> str:
        # Slice Q — resolve exchange when caller omits it (e.g. chase.py
        # doesn't pass exchange to broker.modify_order). Pre-fix: empty
        # string raised ValueError from _groww_exchange_and_segment.
        #
        # 2026-10 audit fix: a PRICE-ONLY modify (quantity/order_type
        # omitted by the caller — the common case for a chase price
        # update) used to default straight to `quantity=0` and
        # `order_type="LIMIT"` regardless of the order's actual current
        # values — sending `quantity=0` to Groww (effectively zeroing
        # the order) and silently flipping e.g. an SL order to LIMIT.
        # Resolve the current row ONCE (shared with the exchange
        # resolution below — one scan, not two) whenever exchange,
        # quantity, OR order_type is missing, and use its real values
        # as the default instead of a hardcoded placeholder.
        exchange = str(kwargs.get("exchange") or "")
        need_qty = kwargs.get("quantity") is None
        need_otype = kwargs.get("order_type") is None
        current_row: dict = {}
        if not exchange or need_qty or need_otype:
            current_row = self._resolve_order_row(order_id)
        if not exchange:
            exchange = str(current_row.get("exchange", ""))
        if not exchange:
            raise ValueError(
                f"modify_order: exchange required and could not be resolved "
                f"from broker.orders() for order_id={order_id!r}"
            )
        _, seg = _groww_exchange_and_segment(exchange)
        quantity = (int(kwargs["quantity"]) if not need_qty
                    else int(current_row.get("quantity") or 0))
        order_type_kite = (kwargs["order_type"] if not need_otype
                           else current_row.get("order_type") or "LIMIT")
        resp = self.groww.modify_order(
            order_type=_ORDER_TYPE_TO_GROWW.get(order_type_kite, "LIMIT"),
            segment=seg,
            groww_order_id=order_id,
            quantity=quantity,
            price=(float(kwargs.get("price")) if kwargs.get("price") else None),
            trigger_price=(float(kwargs.get("trigger_price"))
                           if kwargs.get("trigger_price") else None),
        )
        # 2026-10 audit fix: the response's own status was previously
        # discarded entirely — a broker-side rejection (bad price,
        # closed market, etc.) returned success to the caller. Mirrors
        # the existing convention in this same file's modify_gtt/
        # cancel_gtt (and Dhan's `status != "success"` pattern).
        if isinstance(resp, dict) and str(resp.get("status", "")).upper() == "ERROR":
            raise RuntimeError(f"Groww modify_order rejected: {resp}")
        return order_id

    @_retry_groww_auth
    def cancel_order(self, order_id: str, **kwargs: Any) -> str:
        # Slice Q — resolve exchange when caller omits it. Pre-fix: default
        # "NSE" silently sent MCX/NFO cancels to the CASH segment.
        exchange = str(kwargs.get("exchange") or "")
        if not exchange:
            exchange = self._resolve_exchange_from_order(order_id)
        if not exchange:
            raise ValueError(
                f"cancel_order: exchange required and could not be resolved "
                f"from broker.orders() for order_id={order_id!r}"
            )
        _, seg = _groww_exchange_and_segment(exchange)
        _GROWW_RATE_LIMITER.throttle("orders")
        resp = self.groww.cancel_order(segment=seg, groww_order_id=order_id)
        # 2026-10 audit fix: response status was previously discarded —
        # see modify_order's identical fix above for rationale.
        if isinstance(resp, dict) and str(resp.get("status", "")).upper() == "ERROR":
            raise RuntimeError(f"Groww cancel_order rejected: {resp}")
        return order_id

    # ── GTT (Groww Smart Orders — single-trigger only) ────────────────
    #
    # Groww supports single-trigger GTT via `create_smart_order` with
    # smart_order_type="GTT". OCO is declared gtt_oco=False in the
    # capability matrix — the orchestrator emulates it via two singles +
    # a pair-watcher; those don't reach this method.
    #
    # Kite shape → Groww `create_smart_order` (GTT variant):
    #   trigger_values[0]  → trigger_price (string)
    #   orders[0]["transaction_type"]  → inferred from trigger direction
    #   trigger direction  → "UP" when trigger > last_price (stop-buy or
    #                         target on short); "DOWN" otherwise (stop-loss
    #                         or target on long).
    #   orders[0]["price"] → order.price (limit price, or absent for MARKET)
    #   orders[0]["order_type"] → order.order_type ("LIMIT" / "MARKET")
    #   orders[0]["transaction_type"] → order.transaction_type
    #
    # Groww Smart Order docs: https://groww.in/trade-api/docs — see
    # "Smart Orders" → "Create Smart Order".
    # The SDK method is `create_smart_order(smart_order_type, segment,
    #   trading_symbol, quantity, product_type, exchange, duration,
    #   trigger_price, trigger_direction, order, ...)`.

    # `place_gtt`/`modify_gtt`/`validate_gtt_exchange` removed
    # (Bracket/Template-GTT removal, T3.1, 2026-11) — confirmed zero
    # callers outside the deleted `backend/api/algo/template_attach.py`.
    # `_parse_oco_id`/`cancel_gtt`/`get_gtts` below are KEPT —
    # `cancel_gtt` still needs to parse a compound `"oco:{a}+{b}"` id
    # for any emulated-OCO GTT that was already resting on the broker
    # before this removal, and `orders_gtt.py` is a standalone,
    # Bracket-independent "view/cancel any broker GTT" feature.

    @staticmethod
    def _parse_oco_id(gtt_id: str) -> tuple[str, str] | None:
        """Parse `"oco:{a}+{b}"` → (a, b). Returns None for plain ids."""
        if not isinstance(gtt_id, str) or not gtt_id.startswith("oco:"):
            return None
        body = gtt_id[4:]
        if "+" not in body:
            return None
        a, b = body.split("+", 1)
        if not (a and b):
            return None
        return a, b

    @_retry_groww_auth
    def cancel_gtt(self, gtt_id: str, *, exchange: str | None = None) -> str:
        """Cancel a Groww GTT (Smart Order). Returns the cancelled gtt_id.

        Sprint C — compound OCO ids dispatch to both singles, each
        cancelled independently so one leg's failure doesn't block the
        other side from being attempted (operator hits an all-or-nothing
        situation otherwise — better one cancelled than zero).

        2026-10 audit fix: pre-fix, a lone leg0 failure with a
        successful leg1 fell through to `return gtt_id` reporting
        unconditional success — only "both legs failed" raised. The
        caller then believed the OCO was fully cancelled while one leg
        was still LIVE on the book. Now ANY leg failure raises (both
        attempts still always run — this only changes whether the
        caller finds out), so the operator is told exactly which leg(s)
        remain armed instead of being told "cancelled" when they are not.

        `exchange` kwarg, when present, lets us resolve the Groww
        segment without the four-way blind retry (CASH → FNO →
        COMMODITY → CURRENCY). Existing callers without exchange in
        hand still work via the legacy fall-through.
        """
        oco = self._parse_oco_id(gtt_id)
        if oco is not None:
            leg0_id, leg1_id = oco
            err0 = None
            err1 = None
            try:
                self.cancel_gtt(leg0_id, exchange=exchange)
            except Exception as e:
                err0 = e
                logger.warning(
                    f"GrowwBroker.cancel_gtt OCO leg0={leg0_id} failed: {e}"
                )
            try:
                self.cancel_gtt(leg1_id, exchange=exchange)
            except Exception as e:
                err1 = e
                logger.warning(
                    f"GrowwBroker.cancel_gtt OCO leg1={leg1_id} failed: {e}"
                )
            if err0 is not None and err1 is not None:
                raise RuntimeError(
                    f"Groww cancel_gtt: both legs failed (leg0={err0}, leg1={err1})"
                )
            if err0 is not None:
                raise RuntimeError(
                    f"Groww cancel_gtt: leg1={leg1_id} cancelled but "
                    f"leg0={leg0_id} is still live — leg0 failed: {err0}"
                )
            if err1 is not None:
                raise RuntimeError(
                    f"Groww cancel_gtt: leg0={leg0_id} cancelled but "
                    f"leg1={leg1_id} is still live — leg1 failed: {err1}"
                )
            return gtt_id
        # cancel_smart_order needs segment + smart_order_type.
        # Audit fix (M-4) — REQUIRE the `exchange` kwarg. Pre-fix
        # legacy callers that didn't carry the segment triggered a
        # blind CASH → FNO → COMMODITY → CURRENCY iteration. If two
        # Groww GTTs from different segments shared a numeric id
        # (possible across order types in Groww's SDK), the fallback
        # would cancel the WRONG one silently. Every internal caller
        # in the codebase (template_attach, _task_oco_pair_watcher)
        # already passes `exchange`; raising here surfaces any future
        # caller that forgets at code-review time rather than at
        # operator-debug time.
        if not exchange:
            raise ValueError(
                f"Groww cancel_gtt requires `exchange` kwarg to resolve "
                f"the Groww segment (CASH / FNO / COMMODITY / CURRENCY). "
                f"Pre-fix this fell through to a blind 4-segment retry "
                f"which could cancel the wrong GTT on numeric-id "
                f"collisions across segments. Pass the originating "
                f"exchange (e.g. 'NFO', 'MCX', 'NSE') so the segment "
                f"resolves deterministically. gtt_id={gtt_id!r}"
            )
        # Resolve BEFORE the try: a bad exchange must surface as its own
        # ValueError, not as an UnboundLocalError on `seg` in the handler.
        _, seg = _groww_exchange_and_segment(exchange)
        try:
            resp = self.groww.cancel_smart_order(
                segment=seg,
                smart_order_type="GTT",
                smart_order_id=gtt_id,
            )
            if isinstance(resp, dict) and resp.get("status", "").upper() == "ERROR":
                raise RuntimeError(f"Groww cancel_gtt rejected: {resp}")
            return gtt_id
        except Exception as e:
            logger.warning(
                f"GrowwBroker.cancel_gtt {gtt_id!r} on {exchange} "
                f"(seg={seg}) failed: {e}"
            )
            raise

    @_retry_groww_auth
    @recoverable("groww.get_gtts", attempts=2, backoff_s=0.5,
                 retry_on=(ConnectionError, TimeoutError))
    def get_gtts(self) -> list[dict]:
        """List all active Groww GTT Smart Orders, normalised to Kite GTT shape.
        Paginates automatically (page_size=50 max per Groww docs)."""
        out: list[dict] = []
        page = 0
        # Same safety cap as the order-list pagination: a looping/pathological
        # API response must not spin forever.
        while page < self._GROWW_ORDER_LIST_MAX_PAGES:
            resp = self.groww.get_smart_order_list(
                smart_order_type="GTT",
                status="ACTIVE",
                page=page,
                page_size=50,
            )
            rows = _extract_groww_gtt_rows(resp)
            if not rows:
                break
            for r in rows:
                out.append(_normalise_groww_gtt_row(r))
            # Groww paginates; if fewer than 50 rows came back we're on the last page
            if len(rows) < 50:
                break
            page += 1
        else:
            logger.warning(
                "GrowwBroker.get_gtts: stopped at the %d-page safety cap "
                "(%d rows) — response never ended", self._GROWW_ORDER_LIST_MAX_PAGES, len(out),
            )
        return out

    def translate_qty(self, exchange: str, raw_qty: int, lot_size: int) -> int:
        # Groww uses CONTRACTS for all exchanges including MCX — no lot
        # conversion needed. Kite/Dhan get the C7 sub-lot/non-multiple/
        # cache-miss guard for free via @exchange_qty_convention (base.py);
        # Groww's override bypassed it entirely (2026-09 orders-page council
        # audit finding #6) since it never delegates to the base method.
        # Apply the same validation explicitly — no unit conversion, but the
        # same malformed-qty conditions must still be refused rather than
        # silently sent through unchanged.
        _validate_exchange_qty_multiple(
            exchange, raw_qty, lot_size, label=self.broker_id
        )
        return raw_qty


# ── Response normalisers ──────────────────────────────────────────────







def _extract_groww_gtt_rows(resp: Any) -> list:
    """Unwrap a Groww get_smart_order_list response into a flat list of rows.
    Handles both {data: {smart_orders: [...]}} and {data: [...]} shapes."""
    data = resp.get("data") if isinstance(resp, dict) else {}
    if isinstance(data, dict):
        return data.get("smart_orders") or data.get("orders") or []
    if isinstance(data, list):
        return data
    return []


def _normalise_groww_gtt_row(r: dict) -> dict:
    """Normalise a single Groww Smart Order row to Kite GTT shape."""
    trig_price  = float(r.get("trigger_price") or 0)
    order_inner = r.get("order") or {}
    return {
        "gtt_id":         str(_first(r, "smart_order_id", "reference_id")),
        "status":         (r.get("status") or "active").lower(),
        "trigger_type":   "single",
        "tradingsymbol":  r.get("trading_symbol") or "",
        "exchange":       r.get("exchange") or "",
        "trigger_values": [trig_price],
        "last_price":     float(r.get("last_price") or 0),
        "orders":         [_groww_build_gtt_order_leg(r, order_inner)],
        "created_at":     r.get("created_at") or "",
        "_raw":           r,
    }

