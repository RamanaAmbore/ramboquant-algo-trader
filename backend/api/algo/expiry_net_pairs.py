"""Who netted against whom in the MCX expiry netting (#126).

The netting pass (`ExpiryEngine._net_commodity_group`) only kept each leg's
residual. The close plan also shows the pairs, so the pass records them here
as it nets: every leg of one netting chain shares one group list, and each
leg carries the signed quantity that was netted away. Recording never
changes the netting result and never raises.
"""

from __future__ import annotations

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

GROUP_ATTR = "_net_group"
NETTED_ATTR = "_netted_qty"


def _sign(q: int) -> int:
    return 1 if q > 0 else -1


def note_pair(leg, partner, remaining_opt: dict, remaining_fut: dict) -> None:
    """Record that `leg` is about to be netted against `partner` (an option
    or a future). Call BEFORE the quantities are reduced."""
    try:
        if partner is None:
            return
        aq = remaining_opt.get(id(leg), 0)
        pool = remaining_opt if id(partner) in remaining_opt else remaining_fut
        bq = pool.get(id(partner), 0)
        net = min(abs(aq), abs(bq))
        if net <= 0:
            return
        for obj, q in ((leg, aq), (partner, bq)):
            setattr(obj, NETTED_ATTR, getattr(obj, NETTED_ATTR, 0) + net * _sign(q))
        group = getattr(leg, GROUP_ATTR, None)
        other = getattr(partner, GROUP_ATTR, None)
        if group is None:
            group = other if other is not None else []
        members = [leg, partner] + ([] if other is None or other is group else list(other))
        for obj in members:
            if not any(obj is m for m in group):
                group.append(obj)
            setattr(obj, GROUP_ATTR, group)
    except Exception as e:
        logger.warning(f"[EXPIRY-PAIRS] pair not recorded: {e}")


def group_of(leg) -> list | None:
    return getattr(leg, GROUP_ATTR, None)


def netted_qty(leg) -> int:
    return int(getattr(leg, NETTED_ATTR, 0) or 0)


def is_future(leg) -> bool:
    return not hasattr(leg, "strike")
