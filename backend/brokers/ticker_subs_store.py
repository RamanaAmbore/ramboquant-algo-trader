"""Live-tick subscription set kept on disk across restarts (#199).

The conn service holds its subscriptions in memory only, so a restart left the
ticker connected with nothing subscribed until a caller asked again; the API
skips symbols it believes are subscribed, and on a deploy it restarts too. The
conn service is the only writer. The file maps `token -> [symbol,
last_requested]`; only the newest MAX_TOKENS requested within MAX_AGE_S are read,
so expired contracts do not accumulate towards Kite's 3000 per connection.
"""
from __future__ import annotations

import json
import os
import time
from collections import Counter

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.state_paths import state_dir

logger = get_logger(__name__)

MAX_AGE_S = 7 * 86400
MAX_TOKENS = 2000  # leaves room below the limit for new subscriptions
_RESTAMP_S = 86400  # an unchanged entry is rewritten at most once a day


def _path() -> str | None:
    override = os.environ.get("RAMBOQ_TICKER_SUBS_PATH")
    if override:
        return override
    if os.environ.get("PYTEST_RUNNING"):
        return None  # never touch the shared state file under pytest
    return os.path.join(state_dir(), "ramboq_ticker_subs.json")


def load() -> dict[int, tuple[str, float]]:
    """{token: (symbol, last_requested)} still in date; {} when unreadable."""
    path = _path()
    if not path:
        return {}
    cutoff = time.time() - MAX_AGE_S
    try:
        with open(path) as fh:
            live = [(int(tok), (str(sym), float(ts)))
                    for tok, (sym, ts) in json.load(fh).items() if float(ts) >= cutoff]
        return dict(sorted(live, key=lambda kv: kv[1][1], reverse=True)[:MAX_TOKENS])
    except FileNotFoundError:
        return {}
    except Exception as exc:
        logger.warning("ticker subscriptions: unreadable file ignored: %s", exc)
        return {}


def remember(pairs: list[tuple[int, str]]) -> None:
    """Merge requested (token, symbol) pairs; an empty symbol keeps the known name."""
    path = _path()
    if not path:
        return
    stored = load()
    now = time.time()
    changed = False
    for tok, sym in pairs:
        old_sym, old_ts = stored.get(tok, ("", 0.0))
        sym = sym or old_sym
        if sym != old_sym or now - old_ts > _RESTAMP_S:
            stored[tok] = (sym, now)
            changed = True
    if not changed:
        return
    try:
        tmp = f"{path}.tmp"
        with open(tmp, "w") as fh:
            json.dump(stored, fh)
        os.chmod(tmp, 0o644)  # the API processes read the names
        os.replace(tmp, path)
    except Exception as exc:
        logger.warning("ticker subscriptions: save failed: %s", exc)


def subscribe_and_remember(ticker, pairs: list[tuple[int, str]]) -> None:
    ticker.subscribe_with_sym(pairs)
    remember(pairs)


def restore_into_ticker() -> None:
    """Queue the saved set on a fresh conn-service ticker; it is sent on connect."""
    stored = load()
    if not stored:
        return
    try:
        from backend.brokers.kite_ticker import get_ticker
        ticker = get_ticker()
        named = [(tok, sym) for tok, (sym, _ts) in stored.items() if sym]
        ticker.subscribe_with_sym(named)
        ticker.subscribe(tok for tok, (sym, _ts) in stored.items() if not sym)
        logger.info("ticker subscriptions: restored %d token(s)", len(stored))
    except Exception:
        logger.exception("ticker subscriptions: restore failed")


def seed_names(token_to_sym: dict[int, str]) -> None:
    """Name restored tokens in an API-side reader so their ticks are not dropped.
    Its `_sym_to_token` stays untouched: `has_sym` is False, callers re-subscribe."""
    stored = load()
    uses = Counter(sym.upper() for sym, _ts in stored.values())
    for tok, (sym, _ts) in stored.items():
        if sym and uses[sym.upper()] == 1:  # same name on two exchanges: wait
            token_to_sym.setdefault(tok, sym)
