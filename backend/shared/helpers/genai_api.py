import re
import socket as _socket

from google import genai
from google.genai import types

from backend.shared.helpers.date_time_utils import timestamp_indian, timestamp_est
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings import get_bool, get_int, get_string
from backend.shared.helpers.utils import secrets, ramboq_config, is_enabled

logger = get_logger(__name__)

# Force IPv4 for Google API hosts. The server binds per-account IPv6 addresses
# for Kite routing; those addresses don't have public egress to Google, so the
# SDK's default IPv6 preference makes generate_content hang. Scoping the
# override to *googleapis.com keeps Kite's IPv6 binding untouched.
_orig_getaddrinfo = _socket.getaddrinfo

def _getaddrinfo_v4_for_google(host, port, family=0, type=0, proto=0, flags=0):
    if host and 'googleapis.com' in str(host):
        family = _socket.AF_INET
    return _orig_getaddrinfo(host, port, family, type, proto, flags)

_socket.getaddrinfo = _getaddrinfo_v4_for_google


def _extract_underlying(tradingsymbol):
    from backend.api.algo.derivatives_symbols import symbol_root  # #66/#81 shared parser
    return symbol_root(tradingsymbol) or tradingsymbol


def _holding_row_line(row) -> "tuple[str, str] | None":
    """Format one holdings row as a text line. Returns (line, sym) or None to skip."""
    sym = row.get('tradingsymbol', '')
    if not sym:
        return None
    qty = int(row.get('quantity', 0) or 0)
    if qty == 0:
        return None
    # 2026-10 audit fix: `fetch_holdings()` (backend/brokers/broker_apis.py)
    # renames the raw broker column 'close_price' -> 'prev_close' as part
    # of the prev_close/ltp invariant (see CLAUDE.md "close_price / ltp
    # invariant"), so by the time this row reaches genai_api.py the
    # 'close_price' key is simply absent -- `row.get('close_price', 0)`
    # always fell through to 0, sending every holding to Gemini with
    # ltp=₹0.00. The live current-price column is 'last_price' (current
    # LTP), NOT 'prev_close' (prior session's close -- a different,
    # intentionally-stale figure that would be semantically wrong here
    # too). Mirrors the fallback chain `_position_row_line` already uses
    # a few lines below, which is why that sibling function was never
    # broken by the same rename.
    ltp     = float(row.get('close_price', 0) or row.get('last_price', 0) or 0)
    avg     = float(row.get('average_price', 0) or 0)
    pnl     = float(row.get('pnl', 0) or 0)
    day_chg = float(row.get('day_change_val', 0) or 0)
    day_pct = float(row.get('day_change_percentage', 0) or 0)
    line = (
        f"    • {sym} (holding) qty={qty} avg=₹{avg:.2f} ltp=₹{ltp:.2f} "
        f"pnl=₹{pnl:,.0f} day_change=₹{day_chg:,.0f} ({day_pct:+.1f}%)"
    )
    return line, sym


def _position_row_line(row) -> "tuple[str, str, str] | None":
    """Format one positions row as a text line. Returns (line, sym, underlying) or None to skip."""
    sym = row.get('tradingsymbol', '')
    if not sym:
        return None
    qty = int(row.get('quantity', 0) or 0)
    if qty == 0:
        return None
    ltp       = float(row.get('close_price', 0) or row.get('last_price', 0) or 0)
    avg       = float(row.get('average_price', 0) or 0)
    pnl       = float(row.get('pnl', 0) or 0)
    direction = 'long' if qty > 0 else 'short'
    underlying = _extract_underlying(sym)
    line = (
        f"    • {sym} ({direction} position) qty={qty} avg=₹{avg:.2f} "
        f"ltp=₹{ltp:.2f} pnl=₹{pnl:,.0f}"
    )
    return line, sym, underlying


def _portfolio_holdings_lines(fetch_holdings) -> tuple[list[str], set[str]]:
    """Build text lines + underlying set from all holdings dataframes."""
    lines: list[str] = []
    underlyings: set[str] = set()
    for df in fetch_holdings():
        if df.empty:
            continue
        for _, row in df.iterrows():
            result = _holding_row_line(row)
            if result is None:
                continue
            line, sym = result
            lines.append(line)
            underlyings.add(sym)
    return lines, underlyings


def _portfolio_positions_lines(fetch_positions) -> tuple[list[str], set[str]]:
    """Build text lines + underlying set from all positions dataframes."""
    lines: list[str] = []
    underlyings: set[str] = set()
    for df in fetch_positions():
        if df.empty:
            continue
        for _, row in df.iterrows():
            result = _position_row_line(row)
            if result is None:
                continue
            line, sym, underlying = result
            lines.append(line)
            underlyings.add(underlying)
            underlyings.add(sym)
    return lines, underlyings


def _get_portfolio_details():
    """Get portfolio holdings + positions with P&L details for the market report prompt."""
    try:
        from backend.brokers.broker_apis import fetch_holdings, fetch_positions
        h_lines, h_under = _portfolio_holdings_lines(fetch_holdings)
        p_lines, p_under = _portfolio_positions_lines(fetch_positions)
        lines      = h_lines + p_lines
        underlyings = h_under | p_under
        logger.info(f"Portfolio for market report: {len(lines)} instruments, {len(underlyings)} underlyings")
        return (
            '\n'.join(lines) if lines else "    • (no current holdings/positions)",
            sorted(underlyings),
        )
    except Exception as e:
        logger.warning(f"Failed to fetch portfolio details: {e}")
        return "    • (no current holdings/positions)", []


def _generate_content_retry_on():
    from google.genai import errors as genai_errors
    return (genai_errors.ServerError,)


def _generate_content(client, **kwargs):
    """Gemini generate_content with retry-then-escalate on server-side errors (503 high demand)."""
    from backend.shared.helpers.recovery import recoverable
    call = recoverable("gemini.generate_content", attempts=3, backoff_s=2.0,
                       retry_on=_generate_content_retry_on())(
        lambda: client.models.generate_content(**kwargs))
    return call()


# ── Failure classification (2026-12-15) ─────────────────────────────────
# `get_market_update` / `get_market_outlook` keep their None-on-failure
# contract; the CAUSE is recorded here so the daily content cycle can tell
# an operator-actionable quota exhaustion (429 RESOURCE_EXHAUSTED) from a
# transient failure when it gives up. Only the class is kept, never the raw
# error text.
from backend.shared.helpers.genai_errors import (  # noqa: E402,F401
    _FALLBACK_FAILURE, _LAST_FAILURE, classify_fallback_failure,
    classify_genai_error, last_genai_failure, last_genai_fallback_failure,
)
from backend.shared.helpers import genai_backup_diag as _d  # noqa: E402
from backend.shared.helpers.genai_backup_diag import last_backup_failure  # noqa: E402,F401

_FALLBACK_ON = ("quota_exhausted", "server_overloaded")
_DEFAULT_FALLBACK_MODEL = "gemini-3.5-flash-lite"


def _fallback_model(primary: str) -> str:
    """Fallback model name ('' = disabled). DB setting `genai.fallback_model`
    over YAML `genai_fallback_model` over the in-code default. Free-tier
    quotas are per model, so a lighter model can still serve while the
    primary is exhausted."""
    name = (get_string(
        "genai.fallback_model",
        str(ramboq_config.get("genai_fallback_model", _DEFAULT_FALLBACK_MODEL)),
    ) or "").strip()
    return "" if name == primary else name


def _generate_with_fallback(client, *, prompt, system_msg):
    """Primary model first; on quota-exhausted / server-overloaded, retry the
    SAME request once on the fallback model. Returns the response; raises the
    last exception (the fallback's, when it was tried) so the caller's
    classification reflects the final failure. At most 2 model attempts.

    The fallback call omits `thinking_config`: flash-lite does not think by
    default, and sending only what every model accepts avoids a parameter
    rejection on the very path that exists to survive a failure."""
    from backend.shared.helpers.genai_helpers import primary_model; primary = primary_model(ramboq_config)
    _FALLBACK_FAILURE["kind"] = None
    common = dict(
        system_instruction=system_msg,
        tools=[types.Tool(google_search=types.GoogleSearch())],
        temperature=float(ramboq_config['genai_temperature']),
        max_output_tokens=int(ramboq_config['genai_max_tokens']),
    )
    try:
        return _generate_content(
            client, model=primary, contents=prompt,
            config=types.GenerateContentConfig(
                thinking_config=types.ThinkingConfig(
                    thinking_budget=get_int(
                        'genai.thinking_budget',
                        int(ramboq_config.get('genai_thinking_budget', 512))),
                ),
                **common),
        )
    except Exception as e:
        kind = classify_genai_error(e)
        fb = _fallback_model(primary) if kind in _FALLBACK_ON else ""
        if not fb:
            raise
        logger.warning(f"[GENAI] primary model {primary} {kind.replace('_', ' ')} "
                       f"- falling back to {fb}")
    try:
        resp = _generate_content(
            client, model=fb, contents=prompt,
            config=types.GenerateContentConfig(**common),
        )
    except Exception as fe:
        _FALLBACK_FAILURE["kind"] = classify_fallback_failure(fe)
        try:
            fe._primary_kind = kind
        except Exception:  # exotic exception without a settable __dict__
            pass
        raise
    _FALLBACK_FAILURE["kind"] = None
    logger.info(f"[GENAI] content produced by fallback model {fb}")
    return resp


def _clean_genai_markdown(resp: str) -> str:
    """Strip markdown emphasis markers + normalize list bullets so raw
    Gemini output renders cleanly. Shared by `get_market_update` and
    `get_market_outlook` so the two never drift into two independently
    maintained copies of the same cleanup regex block."""
    resp = re.sub(r'\*\*([^*]+)\*\*', r'\1', resp)           # **bold** → bold
    resp = resp.replace('**', '')                             # drop stray **
    resp = re.sub(r'\*(\S(?:[^*\n]*?\S)?)\*', r'\1', resp)   # *text* → text
    resp = re.sub(r'(?<!\w)_(\S(?:[^_\n]*?\S)?)_(?!\w)', r'\1', resp)  # _text_ → text
    # Normalize all list markers: leading spaces + * or - or • + any ws → "* "
    resp = re.sub(r'(?m)^[ \t]*[-*•][ \t]+', '* ', resp)
    # But region/category headings (India:, Global:, Asia:, etc.) should
    # render as plain headings, not bullets.
    resp = re.sub(
        r'(?im)^\*\s+((?:india|global|asia|europe|us|usa|commodities|currencies|crypto(?:s|currencies)?|indices|summary|outlook|fii|dii)\b[A-Za-z /&\-]*:)',
        r'\1', resp,
    )
    return resp


# ── Optional backup provider (2026-12-16) ───────────────────────────────
# Third hop after Gemini primary -> `genai.fallback_model`: an
# OpenAI-compatible chat-completions endpoint, market update ONLY. It gets a
# PORTFOLIO-FREE prompt (no holdings/positions/accounts, by construction: the
# builder has no portfolio parameter and a fail-closed guard rejects any
# prompt still mentioning a portfolio). Since #48 the outlook uses it too, via
# genai_backup_outlook (Portfolio Impact section dropped).
_BACKUP_DISCLAIMER_OLD = "AI (Gemini) with Google Search grounding"
_BACKUP_DISCLAIMER_NEW = "AI (backup model) from exchange data and news headlines"
_BACKUP_FORBIDDEN = re.compile(r"portfolio|\{\{|holding|position[s ]", re.I)


def backup_provider_config() -> "dict | None":
    """{base_url, model, api_key, timeout_s} when the backup provider is
    enabled and fully configured, else None. The base URL must be https
    (loopback http allowed) so the bearer key never travels in clear."""
    if not get_bool("genai.backup_provider_enabled", False):
        return None
    base = (get_string("genai.backup_base_url", "") or "").strip().rstrip("/")
    model = (get_string("genai.backup_model", "") or "").strip()
    key = str(secrets.get("genai_backup_api_key") or "").strip()
    if not (base and model and key):
        return None
    if not (base.startswith("https://") or base.startswith("http://127.0.0.1")
            or base.startswith("http://localhost")):
        logger.warning("[GENAI-BACKUP] base URL must be https - backup provider disabled")
        return None
    return {"base_url": base, "model": model, "api_key": key,
            "timeout_s": max(5, get_int("genai.backup_timeout_s", 40))}


def build_backup_market_prompt(now_ist: str, data_context: str,
                               portfolio_text: "str | None" = None,
                               underlyings: "list[str] | None" = None) -> "tuple[str, str]":
    """(system_msg, user_prompt) for the backup provider. With `portfolio_text` None
    (the external-agent publish route) the prompt is portfolio-free: the portfolio items
    are stripped and a fail-closed guard raises ValueError if portfolio text remains.
    With `portfolio_text` (the in-process hop) the SAME template Gemini gets is used and
    the placeholder is filled exactly as `get_market_update` does."""
    user = ramboq_config['genai_user_msg'].replace(_BACKUP_DISCLAIMER_OLD, _BACKUP_DISCLAIMER_NEW)
    system = ramboq_config['genai_system_msg']
    if portfolio_text is None:
        user = re.sub(r'(?m)^[ \t]*4\.\s*\*Portfolio Highlights\*.*\n?', '', user)
        user = re.sub(r'(?m)^([ \t]*)5\.(\s*\*Insights)', r'\g<1>4.\2', user)
        user = user.replace("Derivatives and Portfolio Highlights", "Derivatives")
        user = re.sub(r'(?mi)^portfolio:[ \t]*\n?\{\{PORTFOLIO_SYMBOLS\}\}[ \t]*\n?', '', user)
        user = user.replace('{{PORTFOLIO_SYMBOLS}}', '')
        forbidden = _BACKUP_FORBIDDEN
    else:
        user = user.replace('{{PORTFOLIO_SYMBOLS}}', portfolio_text)
        user += "\n\nKey underlyings to cover (include any major price movements, news, or corporate actions): " \
                + (', '.join((underlyings or [])[:50]) or 'none')
        forbidden = re.compile(r"\{\{")
    tmpl = (
        f"Current date and time: {now_ist}\n\n{user}\n\n"
        "You have no web access. Use ONLY the verified data below for any "
        "index level, price or headline; for anything not listed, describe "
        "direction in words or omit it - never invent a number.\n\n"
    )
    # Guard the template only; the public data block follows it (a headline may say "portfolio").
    if forbidden.search(system) or forbidden.search(tmpl):
        raise ValueError("backup prompt still contains unresolved or portfolio-related text")
    return system, f"{tmpl}{data_context}"


def _backup_http_client(timeout_s: int):
    """Sync httpx client. IPv4-only: the server's IPv6 addresses only route
    to Kite, so an arbitrary host would hang on happy-eyeballs IPv6."""
    import httpx
    return httpx.Client(
        transport=httpx.HTTPTransport(local_address="0.0.0.0"),
        timeout=httpx.Timeout(float(timeout_s), connect=5.0),
    )


def _call_backup_provider(system_msg: str, prompt: str) -> "str | None":
    """One chat-completions call. Returns text or None. Logs only the
    exception class / HTTP status, never the key, URL or response body."""
    cfg = backup_provider_config()
    if cfg is None:
        return None
    payload = {"model": cfg["model"], "messages": [
        {"role": "system", "content": system_msg}, {"role": "user", "content": prompt}],
        "max_tokens": int(ramboq_config['genai_max_tokens'])}
    if not cfg["model"].startswith("claude-"):  # Claude 5.x rejects `temperature` with a 400
        payload["temperature"] = float(ramboq_config['genai_temperature'])
    _d.begin_attempt()
    try:
        with _backup_http_client(cfg["timeout_s"]) as client:
            r = client.post(
                cfg["base_url"] + "/chat/completions",
                headers={"Authorization": f"Bearer {cfg['api_key']}"},
                json=payload,
            )
        if r.status_code != 200:
            _d.note_backup_outcome(_d.classify_backup_failure(status=r.status_code, body=(r.text or "")[:400]), r.status_code)
            return None
        text = r.json()["choices"][0]["message"]["content"]
        ok = isinstance(text, str) and bool(text.strip())
        _d.note_backup_outcome(None if ok else "empty_response", 200)
        return text if ok else None
    except Exception as e:  # never log str(e): may embed URL/headers
        _d.note_backup_outcome(_d.classify_backup_failure(exc=e))
        return None


def _market_update_via_backup(now_ist: str, backup_context: "str | None") -> "str | None":
    """Backup hop for the market update. Needs a non-empty verified-data
    context (no context -> no backup: it would hallucinate prices)."""
    if not backup_context or backup_provider_config() is None:
        return None
    try:
        portfolio_text, underlyings = _get_portfolio_details()
        system, prompt = build_backup_market_prompt(now_ist, backup_context, portfolio_text, underlyings)
    except ValueError as e:
        logger.warning(f"[GENAI-BACKUP] skipped: {e}")
        return None
    text = _call_backup_provider(system, prompt)
    if not text:
        return None
    logger.info("[GENAI-BACKUP] market update produced by backup provider")
    return _clean_genai_markdown(text)


def get_market_update(strict: bool = False, backup_context: "str | None" = None):
    """
    Return the AI-generated market report.

    Default (strict=False): on any failure (genai disabled, not prod-capable,
    empty response, exception) returns the YAML static fallback.
    strict=True: return None in those failure cases so callers can decide
    what to show rather than serving stale static content.

    Provider chain: Gemini primary -> `genai.fallback_model` -> optional
    backup provider (only when `backup_context`, a portfolio-free verified
    data block, is supplied and the backup is configured). The failure class
    recorded by `last_genai_failure()` is ALWAYS Gemini's (so the quota-block
    marker still fires); it is cleared only when some provider produced content.
    """
    now = timestamp_indian()
    now_est = timestamp_est()
    formatted_ist = now.strftime('%a, %b %d, %Y, %I:%M %p IST')
    formatted_est = now_est.strftime('%a, %b %d, %Y, %I:%M %p %Z')
    logger.info(f'GenAI for market update invoked at {formatted_ist}')

    message = f"Market Report — {formatted_ist} | {formatted_est}"
    fallback = None if strict else ramboq_config['market'].replace("Market Report", message)

    if not is_enabled('genai'):
        logger.info("GenAI skipped — disabled for this environment")
        return fallback

    try:
        client = genai.Client(api_key=secrets["gemini_api_key"])

        # Dynamically inject portfolio with P&L details from holdings + positions
        portfolio_text, underlyings = _get_portfolio_details()
        user_msg = ramboq_config['genai_user_msg'].replace('{{PORTFOLIO_SYMBOLS}}', portfolio_text)
        # Add underlyings list for the model to focus on
        underlying_list = ', '.join(underlyings[:50]) if underlyings else 'none'
        user_msg += f"\n\nKey underlyings to cover (include any major price movements, news, or corporate actions): {underlying_list}"

        prompt = (
            f"Current date and time: {formatted_ist} IST | {formatted_est} EST\n\n"
            f"{user_msg}"
        )

        # gemini-3.5-flash consumes part of max_output_tokens on internal "thinking"
        # before emitting the answer. Cap thinking to a small budget so the full
        # response fits within max_output_tokens — otherwise the market report
        # gets truncated mid-sentence.
        response = _generate_with_fallback(
            client, prompt=prompt, system_msg=ramboq_config['genai_system_msg'])

        resp = response.text
        if not resp:
            logger.warning("Gemini returned empty response — using fallback")
            return fallback

        resp = _clean_genai_markdown(resp)

        logger.info(resp)
        _LAST_FAILURE["kind"] = None
        return resp

    except Exception as e:
        _LAST_FAILURE["kind"] = classify_genai_error(e)
        from backend.shared.helpers.recovery import already_logged
        if not already_logged(e):
            logger.error(f"Gemini market update failed: {e}")
        backup = _market_update_via_backup(formatted_ist + " IST | " + formatted_est + " EST", backup_context)
        if backup:
            _LAST_FAILURE["kind"] = None
            return backup
        return fallback


def get_market_outlook(market_content: "str | None", recent_headlines: "list[str] | None" = None,
                       backup_context: "str | None" = None):
    """
    Return a Gemini-generated QUALITATIVE month-ahead market outlook/thesis:
    directional bias + named catalysts/risks per asset class (NSE/Nifty
    index, gold, silver, copper, crude oil, USD/INR, major stock/sector
    themes), and how the CURRENT held positions/holdings
    (`_get_portfolio_details()`) would likely be affected. The prompt
    explicitly instructs Gemini NOT to give numeric price-point forecasts
    — qualitative direction/thesis with named reasons only.

    Pure function, caller supplies DB-derived context — this function does
    NOT itself query the DB for `market_content`/`recent_headlines`
    (consistent with `_get_portfolio_details` already being a caller-
    supplied-context helper rather than this function reaching into the
    DB itself). `market_content` is that day's already-generated
    MarketReport content; `recent_headlines` is a list of recent headline
    title strings (display-window news).

    There is no YAML static fallback for this content (unlike
    `get_market_update`) — returns None on ANY failure (genai disabled,
    not prod-capable, empty response, exception) so callers decide what
    to show (the live route is DB-read-only and never calls this
    directly; only the background daily-refresh cycle does, and it
    already has its own retry-until-08:00 logic for a None result).
    """
    now = timestamp_indian()
    now_est = timestamp_est()
    formatted_ist = now.strftime('%a, %b %d, %Y, %I:%M %p IST')
    formatted_est = now_est.strftime('%a, %b %d, %Y, %I:%M %p %Z')
    logger.info(f'GenAI for market outlook invoked at {formatted_ist}')

    if not is_enabled('genai'):
        logger.info("GenAI skipped for market outlook — disabled for this environment")
        return None

    try:
        client = genai.Client(api_key=secrets["gemini_api_key"])

        portfolio_text, underlyings = _get_portfolio_details()
        headlines = recent_headlines or []
        headlines_text = '\n'.join(f"- {h}" for h in headlines[:50]) or "(no recent headlines)"

        user_msg = (
            ramboq_config['genai_outlook_user_msg']
            .replace('{{PORTFOLIO_SYMBOLS}}', portfolio_text)
            .replace('{{MARKET_REPORT}}', market_content or "(no market report available)")
            .replace('{{RECENT_HEADLINES}}', headlines_text)
        )
        underlying_list = ', '.join(underlyings[:50]) if underlyings else 'none'
        user_msg += f"\n\nKey underlyings currently held (consider impact on these specifically): {underlying_list}"

        prompt = (
            f"Current date and time: {formatted_ist} IST | {formatted_est} EST\n\n"
            f"{user_msg}"
        )

        response = _generate_with_fallback(
            client, prompt=prompt, system_msg=ramboq_config['genai_outlook_system_msg'])

        resp = response.text
        if not resp:
            logger.warning("Gemini returned empty response for market outlook")
            return None

        resp = _clean_genai_markdown(resp)

        logger.info(resp)
        _LAST_FAILURE["kind"] = None
        return resp

    except Exception as e:
        _LAST_FAILURE["kind"] = classify_genai_error(e)
        from backend.shared.helpers.recovery import already_logged
        if not already_logged(e):
            logger.error(f"Gemini market outlook failed: {e}")
        from backend.shared.helpers.genai_backup_outlook import outlook_via_backup
        backup = outlook_via_backup(formatted_ist + " IST | " + formatted_est + " EST", backup_context,
                                    recent_headlines, market_content)
        if backup:
            _LAST_FAILURE["kind"] = None
        return backup


if __name__ == "__main__":
    print(get_market_update())
