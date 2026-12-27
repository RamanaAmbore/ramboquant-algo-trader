"""Backup AI provider diagnostics (#51): classify and log every backup attempt.

The backup call used to return None quietly, so a billing refusal was invisible
and the give-up alert named only Gemini's class. This module never sees the key
or any prompt text: classification reads the HTTP status, the exception class
and (for billing detection only) a short slice of the provider's error body;
the body is never logged or stored.
"""
from __future__ import annotations

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_LAST: "dict[str, str | None]" = {"kind": None}

#: Every failure class raises its own routed alert, once per class per IST day
#: (operator 2026-12-27: every failure needs a Telegram alert). Filled below.
ACTIONABLE: "tuple[str, ...]" = ()

BACKUP_CAUSE_TEXT = {
    "billing": "Backup provider refused the call: billing/credit balance too low - top up the provider account",
    "auth": "Backup provider rejected the API key (auth) - check genai_backup_api_key",
    "rate_limit": "Backup provider rate limited the call",
    "timeout": "Backup provider call timed out - check genai.backup_timeout_s and the base URL",
    "bad_model": "Backup provider rejected the model or URL (not found) - check genai.backup_model / genai.backup_base_url",
    "server_error": "Backup provider server error (5xx)",
    "empty_response": "Backup provider returned an empty or malformed response",
    "other": "Backup provider call failed (see log)",
}

ACTIONABLE = tuple(BACKUP_CAUSE_TEXT)

_BILLING_WORDS = ("credit", "billing", "balance", "insufficient", "payment", "quota")


def classify_backup_failure(status: "int | None" = None, exc: "BaseException | None" = None,
                            body: str = "") -> str:
    """'billing'|'auth'|'rate_limit'|'timeout'|'bad_model'|'server_error'|'other'."""
    if exc is not None:
        name = type(exc).__name__.lower()
        return "timeout" if "timeout" in name else "other"
    low = (body or "").lower()
    billing_text = any(w in low for w in _BILLING_WORDS)
    if status == 402 or (status in (400, 403, 429) and billing_text):
        return "billing"
    if status in (401, 403):
        return "auth"
    if status == 429:
        return "rate_limit"
    if status in (404, 410) or (status == 400 and "model" in low):
        return "bad_model"
    if status is not None and 500 <= status <= 599:
        return "server_error"
    return "other"


def begin_attempt() -> None:
    """Clear the previous attempt's class (None = not tried, or it succeeded)."""
    _LAST["kind"] = None


def note_backup_outcome(kind: "str | None", status: "int | None" = None) -> None:
    """Log ONE line for this attempt (class + HTTP status only) and remember it."""
    _LAST["kind"] = kind
    http = f" http={status}" if status is not None else ""
    if kind is None:
        logger.info(f"[GENAI-BACKUP] attempt outcome=ok{http}")
    else:
        logger.warning(f"[GENAI-BACKUP] attempt outcome=failed class={kind}{http}")


def last_backup_failure() -> "str | None":
    """Class of the most recent backup failure, None when the last attempt
    succeeded or no attempt was made since the last begin_attempt()."""
    return _LAST["kind"]


def backup_cause_sentence() -> str:
    """Operator text for the give-up alert ('' when the backup did not fail)."""
    kind = _LAST["kind"]
    if kind is None:
        return ""
    return f"Backup provider: {kind}. " + BACKUP_CAUSE_TEXT.get(kind, BACKUP_CAUSE_TEXT["other"]) + "."
