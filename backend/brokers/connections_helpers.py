"""Pure helpers for connections.py: lock-name sanitiser and HTTP error-message extractor.

Moved verbatim out of connections.py (facade split, no behaviour change).
"""




def _safe_lock_name(account: str) -> str:
    """Sanitize account name for use as a filename component.

    DhanConnection._cache_key() returns "dhan:DH6847" — the colon is
    not valid in a filename path on some filesystems (and is confusing
    on Linux). Replace colons and slashes so the lock path is portable.
    """
    return account.replace(":", "_").replace("/", "_")


def _extract_http_error_message(e: Exception) -> str:
    """Pull the real actionable error text out of an HTTP/SDK exception.

    `response.raise_for_status()` raises `requests.exceptions.HTTPError`,
    whose default `str()` is just e.g. "400 Client Error: Bad Request for
    url: ...". Zerodha's actual response body carries the useful detail —
    e.g. `{"status":"error","message":"Invalid CAPTCHA values.",
    "data":{"captcha":true},"error_type":"InputException"}` — but nothing
    in this file read it before this fix (F2, 2026-11-20 incident:
    account ZG0790 was blocked by a Zerodha CAPTCHA challenge for ~8.5h
    and every log line/event just said "400 Bad Request", with no
    indication of WHY).

    Resolution order:
      1. `e.response.json()["message"]` — the real Zerodha error body.
      2. `e.response.text[:200]` — raw body when it isn't JSON or has no
         "message" key (still more useful than a bare status line).
      3. `str(e)[:200]` — the exception's own string when there's no
         `.response` at all (e.g. a network-level error, or an exception
         raised directly by the Kite SDK with no HTTP response object).
    """
    response = getattr(e, "response", None)
    if response is not None:
        try:
            body = response.json()
            if isinstance(body, dict) and body.get("message"):
                return str(body["message"])[:200]
        except Exception:
            pass
        try:
            text = response.text
            if text:
                return text[:200]
        except Exception:
            pass
    return str(e)[:200]
