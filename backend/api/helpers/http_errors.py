"""One helper for turning an unexpected exception into a safe HTTP error.

Raw exception text (SQL fragments, broker payloads, file paths, account
codes) must never reach an API client. ``internal_http_error`` logs the full
exception server-side and returns an ``HTTPException`` carrying only a
generic message.
"""
from __future__ import annotations

from litestar.exceptions import HTTPException

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

GENERIC_DETAIL = "Internal server error"


def internal_http_error(
    exc: BaseException,
    *,
    status_code: int = 500,
    detail: str = GENERIC_DETAIL,
    context: str = "",
) -> HTTPException:
    """Log ``exc`` (with traceback) and build a generic ``HTTPException``.

    Usage: ``raise internal_http_error(e, context="holdings")``.
    """
    logger.error(
        f"HTTP {status_code} {context}: {exc!r}".strip(),
        exc_info=exc,
    )
    return HTTPException(status_code=status_code, detail=detail)
