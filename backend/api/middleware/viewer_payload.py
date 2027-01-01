"""What a limited viewer may receive: no raw broker payloads, no account or
client ids.

A limited viewer is one who is not signed in: anonymous / demo, or a token that
does not verify (operator rule 2026-12-24, #33). Everything such a viewer gets from `/api/` (and from the two
websockets, see `routes/ws.py`) passes through here, so rows already stored in
the database are covered too. Privileged viewers are not touched.

Fail closed: structured text that cannot be parsed is not returned.
"""
from __future__ import annotations

import gzip
import json
import re
from typing import Any

import msgspec
from litestar.connection import ASGIConnection
from litestar.middleware import ASGIMiddleware
from litestar.types import ASGIApp, Message, Receive, Scope, Send

from backend.shared.helpers import utils
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Skipped: the symbol master (large, public), the website's own text, and the
# auth responses (session tokens must not be rewritten). `firm-nav` is public
# data, not a token, so it is checked like any other route.
_EXEMPT_PREFIXES: tuple[str, ...] = ("/api/auth/", "/api/config", "/api/instruments")
_NOT_EXEMPT: tuple[str, ...] = ("/api/auth/firm-nav",)

_ACCOUNT_KEYS = frozenset({
    "account", "accounts", "accountid", "accountids", "acct", "accountssnapshot",
    "accountsnapshot", "staleaccounts", "assignedaccounts",
})
_CLIENT_ID_KEYS = frozenset({"userid", "ucc", "loginid", "placedby", "kiteuserid"})
_CLIENT_ID_SUFFIXES = ("clientid", "clientcode")
_PAYLOAD_JSON_KEYS = frozenset({"payloadjson", "holdjson"})
# Instrument and order references look like ids but are not account data.
_EXEMPT_KEYS = frozenset({"symbol", "tradingsymbol", "symbols", "underlying", "root", "contract", "ts"})
_EXEMPT_SUFFIXES = ("orderid", "orderids", "gttid", "tradeid", "requestid", "symbols", "underlyings")
_RAW_KEYS = frozenset({"raw", "brokerpayload", "brokerresponse"})

# Account-code shapes only (registered codes are replaced first). Narrower than
# `mask_account_in_text` on purpose: names such as NIFTY50 must survive.
_ACCT_RE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z]{2,3}\d{3,8}|[A-Z]{2}\d{2}[A-Z]{2})(?![A-Za-z0-9])")
_LABELLED_ID_RE = re.compile(
    r"""(?i)((?:(?:client|user)[ _-]?(?:id|code)|\bucc)["']?\s*(?:is\s+)?[:=#]?\s*["']?)([A-Za-z]*\d[A-Za-z0-9]*)"""
)
# A digit run inside an upper-case name (an option symbol) is not an id.
_LONG_DIGITS_RE = re.compile(r"(?<![A-Z\d])(?<!\d\.)\d{9,12}(?![A-Z]|\.?\d)")
_FRAGMENT_RE = re.compile(r"""\{\s*["']|\[\s*\{""")
_MAX_DEPTH = 25


def is_limited_viewer(connection: ASGIConnection) -> bool:
    """True when the caller must not see account data or broker payloads."""
    from backend.api.auth_guard import should_mask_accounts
    return should_mask_accounts(connection)


def _norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def _is_raw_key(key: str) -> bool:
    low = key.lower()
    return (low.startswith(("_raw", "raw_")) or low.endswith("_raw") or _norm(low) in _RAW_KEYS)


def _replace_registered(text: str) -> str:
    for code in sorted(utils._REGISTRY, key=len, reverse=True):
        if code.lower() in text.lower():
            text = re.sub(re.escape(code), utils.mask_account(code), text, flags=re.IGNORECASE)
    return text


def _mask_free_text(text: str) -> str:
    text = _replace_registered(text)
    text = _LABELLED_ID_RE.sub(lambda m: m.group(1) + "####", text)
    text = _ACCT_RE.sub(lambda m: utils.mask_account(m.group(0)), text)
    return _LONG_DIGITS_RE.sub("####", text)


def stored_summary(path: str, status: int, summary):
    """#33: order errors show real account ids on screen and are stored masked.
    A basket reports leg errors inside a 2xx, so its summary is always masked."""
    failed = status >= 400 and path.startswith("/api/orders")
    if not summary or not (failed or path.startswith("/api/orders/basket")):
        return summary
    return _ACCT_RE.sub(lambda m: utils.mask_account(m.group(0)), _replace_registered(str(summary)))


def _mask_fragments(text: str, depth: int) -> str:
    """Free text with JSON embedded in it: parse and redact each fragment; cut
    the text at the first fragment that does not parse."""
    out, pos = [], 0
    while (match := _FRAGMENT_RE.search(text, pos)) is not None:
        try:
            value, end = json.JSONDecoder().raw_decode(text, match.start())
        except ValueError:
            return "".join(out) + _mask_free_text(text[pos:match.start()]) + "{…}"
        out.append(_mask_free_text(text[pos:match.start()]))
        out.append(json.dumps(redact(value, depth + 1)))
        pos = end
    out.append(_mask_free_text(text[pos:]))
    return "".join(out)


def redact_text(text: str, depth: int = 0) -> str:
    """Stored `detail`, messages and websocket frames: JSON or free text."""
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        try:
            value = json.loads(stripped)
        except ValueError:
            # "[telegram] sent" is prose; `{…` or `[{…` cut short is a payload.
            if stripped.startswith(("{", "[{", '["', "[[")):
                return ""
        else:
            clean = redact(value, depth + 1)
            return text if clean == value else json.dumps(clean)
    clean = _mask_fragments(text, depth)
    return "" if "_raw" in clean else clean


def _redact_payload_json(text: str, depth: int) -> str | None:
    """A column that must be JSON: anything unparseable is withheld."""
    try:
        value = json.loads(text)
    except ValueError:
        return None
    clean = redact(value, depth + 1)
    return text if clean == value else json.dumps(clean)


def _mask_account_value(value: Any, depth: int) -> Any:
    if isinstance(value, list):
        return [_mask_account_value(v, depth + 1) for v in value]
    if isinstance(value, dict):
        return redact(value, depth + 1)
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= 100_000:
        return "####"
    if not isinstance(value, str) or "#" in value:
        return value
    return ",".join(utils.mask_account(part.strip()) for part in value.split(",") if part.strip())


def _redact_member(key: str, value: Any, depth: int) -> Any:
    nk = _norm(key)
    if nk in _ACCOUNT_KEYS:
        return _mask_account_value(value, depth)
    # A small integer `user_id` is our own database key, not a broker id.
    own_key = nk == "userid" and isinstance(value, int) and value < 10**8
    if not own_key and (nk in _CLIENT_ID_KEYS or nk.endswith(_CLIENT_ID_SUFFIXES)):
        return value if value in (None, "") else "####"
    if nk in _PAYLOAD_JSON_KEYS and isinstance(value, str):
        return _redact_payload_json(value, depth)
    if nk in _EXEMPT_KEYS or nk.endswith(_EXEMPT_SUFFIXES):
        if isinstance(value, str):
            return _replace_registered(value)
        if isinstance(value, list):
            return [_replace_registered(v) if isinstance(v, str) else redact(v, depth + 1) for v in value]
    return redact(value, depth + 1)


def redact(value: Any, depth: int = 0) -> Any:
    """Redacted copy of a JSON-shaped value. The input is never mutated."""
    if depth > _MAX_DEPTH:
        return None
    if isinstance(value, dict):
        return {
            _mask_free_text(k): _redact_member(k, v, depth)
            for k, v in value.items() if not _is_raw_key(k)
        }
    if isinstance(value, list):
        return [redact(v, depth + 1) for v in value]
    if isinstance(value, str):
        return redact_text(value, depth)
    return value


def _redact_body(body: bytes, gzipped: bool) -> bytes:
    if not body:
        return body
    value = msgspec.json.decode(gzip.decompress(body) if gzipped else body)
    clean = redact(value)
    if clean == value:
        return body
    out = msgspec.json.encode(clean)
    return gzip.compress(out) if gzipped else out


class _JsonRedactor:
    """`send` wrapper: holds a JSON response until it is complete, then redacts."""

    def __init__(self, send: Send) -> None:
        self.send = send
        self.start: dict | None = None
        self.chunks: list[bytes] = []

    async def __call__(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = {k.lower(): v for k, v in message.get("headers", [])}
            if b"json" in headers.get(b"content-type", b""):
                self.start = dict(message)
                return
        if self.start is None or message["type"] != "http.response.body":
            await self.send(message)
            return
        self.chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            await self._flush()

    async def _flush(self) -> None:
        headers = list(self.start.get("headers", []))
        gzipped = any(k.lower() == b"content-encoding" and v == b"gzip" for k, v in headers)
        status = self.start["status"]
        try:
            body = _redact_body(b"".join(self.chunks), gzipped)
        except Exception as exc:
            logger.error("viewer payload redaction failed, response withheld: %s", type(exc).__name__)
            status, body = 500, b'{"detail":"unavailable"}'
            headers = [(k, v) for k, v in headers if k.lower() != b"content-encoding"]
        headers = [(k, v) for k, v in headers if k.lower() != b"content-length"]
        headers.append((b"content-length", str(len(body)).encode()))
        await self.send({**self.start, "status": status, "headers": headers})
        await self.send({"type": "http.response.body", "body": body, "more_body": False})


class ViewerPayloadMiddleware(ASGIMiddleware):
    async def handle(self, scope: Scope, receive: Receive, send: Send, next_app: ASGIApp) -> None:
        path = scope.get("path") or ""
        if (scope.get("type") == "http" and path.startswith("/api/")
                and (path.startswith(_NOT_EXEMPT) or not path.startswith(_EXEMPT_PREFIXES))
                and is_limited_viewer(ASGIConnection(scope))):
            send = _JsonRedactor(send)
        await next_app(scope, receive, send)
