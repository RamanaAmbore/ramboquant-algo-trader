"""Backend SSOT patterns: ONE definition, used by the push ratchet (backend/tests/test_ssot_guards.py) and
by the standing checks (hyglib/standing.py). Stdlib only."""
import re

_XC = r"['\"](?:NSE|BSE|NFO|BFO|MCX|NCO|CDS|BCD)['\"]"
RULES = {
    # wall-clock helpers: use timestamp_indian()/trading-session helpers, never the host clock, in the API layer
    "naive_now": (("backend/api/",), re.compile(r"\b(?:date\.today\(\)|datetime\.now\(\))")),
    # 5xx details must not leak exception text
    "detail_str_e": (("backend/",), re.compile(r"detail\s*=\s*str\(\s*e\s*\)")),
    # exchange sets live in backend/shared/exchanges.py
    # (#44) also any tuple/list/set/frozenset literal of 3+ registered exchange codes, not only the NFO-first tuple shape
    "exchange_tuple": (("backend/",), re.compile(
        r"\(\s*['\"]NFO['\"]\s*,\s*['\"](?:BFO|MCX|NSE|BSE)['\"]"
        r"|[\(\[\{]\s*" + _XC + r"(?:\s*,\s*" + _XC + r"){2,}")),
    # silent swallow
    "except_pass": (("backend/",), re.compile(r"except Exception(?: as \w+)?:\s*\n\s*pass\b")),
    # fire-and-forget tasks must be retained (spawn_retained)
    "bare_create_task": (("backend/",), re.compile(r"asyncio\.create_task\(")),
    # (#187) a broker's previous close: routes read price and previous close from
    # helpers/price_for.py, never from a new `ohlc["close"]` read
    "ohlc_close": (("backend/api/",), re.compile(
        r"""ohlc\w*[^\n]{0,20}?(?:\.get\(\s*|\[\s*)['"]close['"]|\bclose_or_(?:none|zero)\(""")),
}
EXEMPT = ("backend/shared/exchanges.py", "backend/shared/helpers/tasks.py")
