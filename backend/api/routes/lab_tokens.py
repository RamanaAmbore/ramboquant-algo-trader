"""MCP confirm-token purpose hashes and mint helpers (pure; the token store and lock stay in the facade).

Extracted verbatim from the routes facade (no behaviour change); the facade re-exports every name.
"""
from __future__ import annotations
import hashlib
from typing import Any
from litestar.exceptions import HTTPException


# ── Phase-3 per-call confirm-token store ──────────────────────────────
# In-process dict — keyed by token, valued by {user_id, purpose_hash,
# expires_at_epoch, used}. Single-use + 60s TTL means the universe of
# live tokens is tiny (< 100 even on the busiest research day), so
# in-memory is fine. Restarting the API invalidates all live tokens;
# the operator just re-mints — exactly the conservative behavior we
# want for a safety surface.
_TOKEN_TTL_SECONDS = 60


def _purpose_hash_place(account: str, symbol: str, side: str, qty: int,
                  order_type: str, mode: str, price: Any, trigger_price: Any) -> str:
    """Identity fingerprint for a PLACE order. Includes every field the
    LLM passes so it can't swap the symbol / side / qty / price.

    `template_slug` parameter removed (Bracket/Template-GTT removal,
    T3.6, 2026-11) — it used to optionally append a `template:<slug>`
    part. The remaining 9-part list is byte-identical to the pre-removal
    template-less fingerprint, so every already-minted token for a
    template-less order (the only kind that ever existed in practice —
    see the removed `_res_resolve_template_slug`'s own docstring) keeps
    its hash unchanged."""
    parts = [
        "place",
        (account or "").upper().strip(),
        (symbol  or "").upper().strip(),
        (side    or "").upper().strip(),
        str(int(qty or 0)),
        (order_type or "").upper().strip(),
        (mode or "").lower().strip(),
        f"{float(price or 0):.4f}",
        f"{float(trigger_price or 0):.4f}",
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _purpose_hash_cancel(account: str, order_id: str, mode: str = "live") -> str:
    """CANCEL pins (account, order_id, mode). The mode binding stops
    a paper-cancel token from being redeemed against the broker, or
    vice versa — different destinations, different risks."""
    parts = [
        "cancel",
        (account  or "").upper().strip(),
        (order_id or "").strip(),
        (mode or "live").lower().strip(),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _purpose_hash_modify(account: str, order_id: str, qty: int,
                         order_type: str, price: Any, trigger_price: Any,
                         mode: str = "live") -> str:
    """MODIFY pins (account, order_id, mode) plus the new values the
    LLM plans to push so it can't bait-and-switch the new price / qty
    after the operator approves a different combination."""
    parts = [
        "modify",
        (account  or "").upper().strip(),
        (order_id or "").strip(),
        str(int(qty or 0)),
        (order_type or "").upper().strip(),
        f"{float(price or 0):.4f}",
        f"{float(trigger_price or 0):.4f}",
        (mode or "live").lower().strip(),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


# Whitelist of agent fields an LLM-driven update is allowed to touch.
# Anything else (status, trade_mode, lifespan_*) stays operator-only —
# the LLM cannot flip an agent active or live through update_agent.
_AGENT_UPDATE_FIELDS = (
    "conditions", "events", "actions",
    "scope", "schedule", "cooldown_minutes", "debounce_minutes",
    "fire_at_time", "description",
    # Phase 22 — operator-tunable tagging + quiet hours
    "tags", "blackout_windows",
)


def _canonical_changes(payload: dict) -> dict:
    """Filter + normalise the operator's proposed-changes dict before
    hashing. Keeping only whitelisted fields prevents the LLM from
    sneaking a status='active' through update_agent."""
    if not isinstance(payload, dict):
        return {}
    out = {}
    for k in _AGENT_UPDATE_FIELDS:
        if k in payload and payload[k] is not None:
            out[k] = payload[k]
    return out


def _purpose_hash_update_agent(agent_slug: str, changes: dict) -> str:
    """UPDATE pins (agent_slug + canonical-JSON of the changes). The
    LLM cannot tweak any field after mint — every key in the
    proposed-changes dict is part of the hash. Empty changes → 400
    at the mint endpoint, so the hash is always over a meaningful
    payload."""
    import json
    canonical = json.dumps(
        _canonical_changes(changes),
        sort_keys=True, separators=(",", ":"),
    )
    parts = [
        "update_agent",
        (agent_slug or "").strip(),
        hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _purpose_hash_agent_status(action: str, agent_slug: str) -> str:
    """ACTIVATE / DEACTIVATE pins (action, agent_slug). The action is
    part of the kind+hash so a deactivate token cannot be redeemed to
    activate (and vice versa), even for the same agent — symmetric
    protection against the LLM bait-and-switching the direction."""
    parts = [
        action.lower().strip(),     # 'activate' or 'deactivate'
        (agent_slug or "").strip(),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _mint_place_hash_and_purpose(data: "MintTokenRequest", acct: str,
                                  qty: int, order_type: str) -> tuple[str, str]:
    """Validate + hash a PLACE mint request."""
    side = (data.side or "").upper().strip()
    mode = (data.mode or "paper").lower().strip()
    sym  = (data.tradingsymbol or "").upper().strip()
    if side not in ("BUY", "SELL"):
        raise HTTPException(status_code=400, detail="side must be BUY or SELL")
    if mode not in ("paper", "live"):
        raise HTTPException(status_code=400, detail="mode must be paper or live")
    if not sym or qty <= 0:
        raise HTTPException(status_code=400,
            detail="tradingsymbol and quantity > 0 are required for place")
    ph = _purpose_hash_place(acct, sym, side, qty, order_type, mode,
                             data.price, data.trigger_price)
    price_chunk = (
        f" @₹{data.price:g}" if data.price else
        (f" trig=₹{data.trigger_price:g}" if data.trigger_price else "")
    )
    purpose = f"PLACE [{mode.upper()}] · {side} {qty} {sym}{price_chunk} · acct={acct}"
    return ph, purpose


def _mint_cancel_hash_and_purpose(data: "MintTokenRequest", acct: str, oid: str) -> tuple[str, str]:
    """Validate + hash a CANCEL mint request."""
    if not oid:
        raise HTTPException(status_code=400, detail="order_id is required for cancel")
    mode_cm = (data.mode or "live").lower().strip()
    if mode_cm not in ("paper", "live"):
        raise HTTPException(status_code=400, detail="mode must be paper or live")
    ph = _purpose_hash_cancel(acct, oid, mode_cm)
    purpose = f"CANCEL [{mode_cm.upper()}] · order_id={oid} · acct={acct}"
    return ph, purpose


def _mint_modify_hash_and_purpose(data: "MintTokenRequest", acct: str,
                                   oid: str, qty: int, order_type: str) -> tuple[str, str]:
    """Validate + hash a MODIFY mint request."""
    if not oid:
        raise HTTPException(status_code=400, detail="order_id is required for modify")
    mode_cm = (data.mode or "live").lower().strip()
    if mode_cm not in ("paper", "live"):
        raise HTTPException(status_code=400, detail="mode must be paper or live")
    ph = _purpose_hash_modify(acct, oid, qty, order_type, data.price, data.trigger_price, mode_cm)
    mod_chunk = " ".join(filter(None, [
        f"qty={qty}" if qty else None,
        f"type={order_type}" if order_type else None,
        f"@₹{data.price:g}" if data.price else None,
        f"trig=₹{data.trigger_price:g}" if data.trigger_price else None,
    ])) or "no changes"
    purpose = f"MODIFY [{mode_cm.upper()}] · order_id={oid} · {mod_chunk} · acct={acct}"
    return ph, purpose


def _mint_agent_status_hash_and_purpose(kind: str, agent_slug: str) -> tuple[str, str]:
    """Validate + hash an ACTIVATE / DEACTIVATE mint request."""
    if not agent_slug:
        raise HTTPException(status_code=400, detail=f"agent_slug is required for {kind}")
    ph = _purpose_hash_agent_status(kind, agent_slug)
    purpose = f"{kind.upper()} · agent={agent_slug}"
    return ph, purpose


def _mint_update_hash_and_purpose(agent_slug: str, proposed: dict) -> tuple[str, str]:
    """Validate + hash an UPDATE-agent mint request."""
    if not agent_slug:
        raise HTTPException(status_code=400, detail="agent_slug is required for update")
    filtered = _canonical_changes(proposed or {})
    if not filtered:
        raise HTTPException(status_code=400,
            detail=(
                "proposed_changes must include at least one of: "
                + ", ".join(_AGENT_UPDATE_FIELDS)
            ))
    ph = _purpose_hash_update_agent(agent_slug, filtered)
    purpose = f"UPDATE · agent={agent_slug} · fields={','.join(sorted(filtered.keys()))}"
    return ph, purpose


_MINT_KIND_WHITELIST = frozenset(("place", "cancel", "modify", "activate", "deactivate", "update"))


_ORDER_KINDS         = frozenset(("place", "cancel", "modify"))


def _res_prune_expired_tokens(tokens_dict: dict, now: int) -> None:
    """Drop entries whose expires_at is in the past. Call while holding
    _token_lock. Extracted from _consume_token to reduce CC there."""
    stale = [t for t, v in tokens_dict.items() if v.get("expires_at", 0) < now]
    for t in stale:
        tokens_dict.pop(t, None)


def _res_mint_dispatch(
    kind: str,
    data: "MintTokenRequest",
    acct: str,
    qty: int,
    oid: str,
    order_type: str,
    agent_slug: str,
) -> tuple[str, str]:
    """Route mint_confirm_token to the correct per-kind hash helper.

    Returns (purpose_hash, purpose_string). Extracted from
    mint_confirm_token to reduce CC there."""
    if kind == "place":
        return _mint_place_hash_and_purpose(data, acct, qty, order_type)
    if kind == "cancel":
        return _mint_cancel_hash_and_purpose(data, acct, oid)
    if kind == "modify":
        return _mint_modify_hash_and_purpose(data, acct, oid, qty, order_type)
    if kind in ("activate", "deactivate"):
        return _mint_agent_status_hash_and_purpose(kind, agent_slug)
    return _mint_update_hash_and_purpose(agent_slug, data.proposed_changes)
