"""Account for an orphan postback row (#56).

A Groww postback carries no account. The broker id is only used as the account
when the real one cannot be resolved deterministically: with exactly ONE loaded
account of that broker the account is certain; with several (or none) it is not,
and the placeholder stays rather than guessing.
"""


def resolve_orphan_account(broker_id: str, account: str) -> str:
    if account:
        return account
    try:
        from backend.brokers.registry import _loaded_accounts, _broker_id_for
        same = [a for a in _loaded_accounts() if _broker_id_for(a) == broker_id]
    except Exception:
        same = []
    return same[0] if len(same) == 1 else broker_id
