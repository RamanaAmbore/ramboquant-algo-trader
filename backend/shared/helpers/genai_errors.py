"""Gemini failure classification and the operator-facing cause text (split out of
genai_api.py / market_content.py to keep both under their file-size caps)."""
from __future__ import annotations

_LAST_FAILURE: "dict[str, str | None]" = {"kind": None}


def classify_genai_error(exc: BaseException) -> str:
    """'quota_exhausted' | 'server_overloaded' | 'other'."""
    primary = getattr(exc, "_primary_kind", None)
    if primary:
        # The fallback model failed after the primary was quota-exhausted /
        # overloaded: the day's real cause is the primary's, never the
        # fallback's own (e.g. a 404 must not hide a 429 and defeat the
        # quota-block marker).
        return primary
    code = getattr(exc, "code", None)
    text = f"{type(exc).__name__} {exc}"
    if code == 429 or "RESOURCE_EXHAUSTED" in text or "429" in text:
        return "quota_exhausted"
    if code in (500, 502, 503, 504) or "UNAVAILABLE" in text or "overloaded" in text.lower():
        return "server_overloaded"
    return "other"


_FALLBACK_FAILURE: "dict[str, str | None]" = {"kind": None}


def classify_fallback_failure(exc: BaseException) -> str:
    """'model_not_found' | 'fallback_failed' - why the fallback model itself failed."""
    text = f"{type(exc).__name__} {exc}"
    if getattr(exc, "code", None) == 404 or "NOT_FOUND" in text:
        return "model_not_found"
    return "fallback_failed"


def last_genai_fallback_failure() -> "str | None":
    """Why the fallback model failed on the most recent generation (None when
    it was not tried or succeeded)."""
    return _FALLBACK_FAILURE["kind"]


def last_genai_failure() -> "str | None":
    """Class of the most recent Gemini failure, or None if the last call
    succeeded (or none has failed since boot)."""
    return _LAST_FAILURE["kind"]


_GENAI_CAUSE_TEXT = {
    "quota_exhausted": (
        "Gemini quota exhausted (429 RESOURCE_EXHAUSTED) - check the plan/billing "
        "and rate limits at aistudio.google.com/rate-limit"
    ),
    "server_overloaded": "Gemini server overloaded/unavailable (5xx)",
    "other": "Gemini call failed (see error log)",
}

_FALLBACK_CAUSE_TEXT = {
    "model_not_found": (
        "The fallback model was rejected as not found - set genai.fallback_model "
        "to a currently available model in /admin/settings"
    ),
    "fallback_failed": "The fallback model also failed",
}
