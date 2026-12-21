"""Pure alert renderers for event agents (split out of event_agents.py, no behaviour change).

Every `_render_*` function takes a log-record dict and returns a message tuple. The
`RENDERS` registry, `register_renderer()` and the dispatch pipeline stay in
`event_agents.py`, which re-exports every name here. Nothing here imports
`event_agents` at import time. These functions never log, so no logger is bound.
"""
import html
from datetime import timezone
from types import SimpleNamespace

from backend.api.algo import alert_routing, fill_notify
from backend.shared.helpers.error_alerts import clean_message


def _render_fill(rec: dict) -> tuple[str, str, str]:
    """Order fill notification — side, qty, symbol, fill price."""
    extra = rec.get("extra") or {}
    row = SimpleNamespace(
        id=extra.get("order_id"), account=extra.get("account"), symbol=extra.get("symbol"),
        exchange=extra.get("exchange"), transaction_type=extra.get("transaction_type"),
        quantity=extra.get("quantity"), fill_price=extra.get("fill_price"), product=extra.get("product"),
        engine=extra.get("engine"), agent_name=extra.get("agent_name"),
        # 2026-11-08 audit fix (item 8) — `agent_id` now rides along too
        # (see `fill_notify.notify_fills()`'s own comment). Without it,
        # a real agent whose name failed to resolve rendered as the
        # false "manual" instead of the honest "Agent #{id}".
        agent_id=extra.get("agent_id"),
    )
    when = rec.get("ts")
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    title, body = fill_notify.format_fill_message(row, when=when)
    # 2026-11-05 live fix (operator: "agent label is not showing at the
    # top... tags at the bottom are not starting in a new line") —
    # `body` already leads with `format_notification_header()`'s origin
    # line (see format_fill_message's own docstring), but a bare
    # (title, body) 2-tuple left `tg` (out[2]) unset. `_send_telegram_
    # html`'s fallback is `tg or f"{title}\n{body}"`, which prepended
    # the redundant "Order filled: ..." title ahead of body, pushing the
    # real "Agent: ..." line down to line 2 — not at the top despite
    # `format_fill_message` building it that way. Matches the
    # established convention every other correctly-behaving renderer in
    # this file uses (`_render_order_cancelled`/`_render_agent_close_
    # hold`/etc.): `tg=body` explicitly, so Telegram sends `body` alone.
    return title, body, body



def _render_chase_cancel(rec: dict) -> tuple[str, str, str]:
    """Chase cancel-and-replace could not confirm the cancel landed.

    Returns `tg=body` explicitly (2026-11-05 fix, same bug class as
    `_render_fill` — see that function's own comment) — `body` already
    leads with `format_notification_header()`'s origin line; a bare
    2-tuple left `_send_telegram_html` to fall back to
    `f"{title}\n{body}"`, pushing the origin line down to line 2."""
    from backend.shared.helpers.utils import mask_account_in_text
    from backend.shared.helpers.date_time_utils import timestamp_display
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    # 2026-10 audit fix: the prior wording
    # "after attempt {attempt}/{quantity-remaining_qty} filled." reads
    # like a fraction (attempt N of M attempts), but the denominator is
    # actually "contracts already filled so far" — an unrelated number.
    # Spelled out unambiguously below.
    filled_so_far = x.get('quantity', 0) - x.get('remaining_qty', 0)
    # 2026-11-06 (operator: "process -> alert agent, agent/manual ->
    # process -> alert agent... this additional info should be also
    # displayed") — "Source: chase triggered manually"/"Source: chase
    # triggered by {agent}" replaces the plain "Agent: {origin}" label.
    # `agent_id` threading is UNCHANGED (still the chase loop's own
    # AlgoOrder context) — it now feeds the trigger half of the new
    # sentence via `resolve_source()`'s branch 1, not the primary label.
    # `source_type`/`source_name` are read from the PRODUCER's own extra
    # dict (chase.py sets them alongside `agent_id`) rather than
    # hardcoded here, so `_agent_tag_line()`'s own `#<process>` tag
    # (built from this SAME `extra` dict) can never disagree with the
    # header text — falls back to the literal default only if a
    # producer somehow omits it.
    origin_header = format_notification_header(
        None, x.get('agent_id'), ist_display=timestamp_display(),
        source_type=x.get('source_type') or "process",
        source_name=x.get('source_name') or "chase",
        trigger_known=_order_scope_trigger_known(x),
    )
    body = (
        f"{origin_header}\n"
        f"{x.get('transaction_type')} {x.get('symbol')} — cancel of order {x.get('order_id')} "
        f"on {x.get('account')} could not be confirmed after attempt "
        f"{x.get('attempt')} ({filled_so_far} contracts filled so far). "
        f"Chase ABORTED, no replacement placed — verify the broker's order "
        f"book; the old order may still be live."
    )
    masked_body = mask_account_in_text(body)
    return "Chase cancel unconfirmed — possible resting duplicate order", masked_body, masked_body


def _render_partial_gtt(rec: dict) -> tuple[str, str, str]:
    """Only some of a parent order's planned GTTs were placed.

    Returns `tg=body` explicitly (2026-11-05 fix — see `_render_fill`'s
    own comment for the bug class)."""
    from backend.shared.helpers.date_time_utils import timestamp_display
    from backend.shared.helpers.alert_utils import format_notification_header
    from backend.shared.helpers.utils import mask_account_in_text
    x = rec.get("extra") or {}
    # 2026-11-06 — "Source: template attach triggered manually/by
    # {agent}" replaces the plain "Agent: {origin}" label. `agent_id`
    # threading is unchanged. `source_type`/`source_name` are read from
    # the producer's own extra dict (`orders_place.py` sets them
    # alongside `agent_id`), so the trailing `#<process>` tag (built
    # from this SAME dict) can never disagree with the header.
    origin_header = format_notification_header(
        None, x.get('agent_id'), ist_display=timestamp_display(),
        source_type=x.get('source_type') or "process",
        source_name=x.get('source_name') or "template attach",
        trigger_known=_order_scope_trigger_known(x),
    )
    # 2026-10 notification-masking audit: `errors` can carry a raw account
    # code (e.g. a broker-resolution KeyError text) — scrub as
    # defense-in-depth, matching `order_failure_messages()`'s pattern.
    errors_text = mask_account_in_text('; '.join(x.get('errors') or [])) or ""
    body = (
        f"{origin_header}\n"
        f"parent #{x.get('parent_row_id')} {x.get('parent_symbol')}: "
        f"{x.get('placed')}/{x.get('planned')} GTTs placed. "
        f"Errors: {errors_text}"
    )
    return "Partial GTT placement", body, body


def _render_template_attach(rec: dict) -> tuple[str, str, str]:
    """Template exit attach outcome — unprotected position, wing skip/reject.

    2026-10 audit fix: leads with `format_notification_header()` (origin
    + dual-tz timestamp) — this renderer previously had NO origin line at
    all, and appended a bare trailing timestamp instead; both are now
    fixed, matching every other order-scoped renderer in this file.
    `agent_id` is read from `x.get('agent_id')`, now populated for all
    four branches (see the `template_attach.py` call sites: wing_hard_reject
    threads `parent_agent_id` through the wing-scan helper chain;
    wing_unprotected reads `result.plan.parent_agent_id`).

    Returns `tg=body` explicitly (2026-11-05 fix — see `_render_fill`'s
    own comment for the bug class) — computed once below rather than
    duplicated at each of the 5 branches' own return."""
    from backend.shared.helpers.date_time_utils import timestamp_display
    from backend.shared.helpers.utils import mask_account_in_text
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    ev = x.get("alert_event")
    ts = timestamp_display()
    # 2026-11-06 — "Source: GTT wing triggered manually/by {agent}"
    # replaces the plain "Agent: {origin}" label. `agent_id` threading
    # is unchanged. `source_type`/`source_name` are read from the
    # producer's own extra dict (`template_attach.py` sets them
    # alongside `agent_id` on all 4 wing_* branches), so the trailing
    # `#<process>` tag can never disagree with the header.
    header = format_notification_header(
        None, x.get('agent_id'), ist_display=ts,
        source_type=x.get('source_type') or "process",
        source_name=x.get('source_name') or "GTT wing",
        trigger_known=_order_scope_trigger_known(x),
    )
    # 2026-10 notification-masking audit: `reason` is free-caller text that
    # can embed a raw broker account code — scrub as defense-in-depth,
    # matching `order_failure_messages()`'s existing pattern.
    reason = mask_account_in_text(str(x.get('reason'))) if x.get('reason') is not None else x.get('reason')
    if ev == "wing_unprotected":
        title, body = ("Unprotected SELL position",
                f"{header}\n"
                f"GTTs placed (ids: {x['gtt_ids_text']}) but wing failed: {reason} | "
                f"order #{x['parent_order_id']} {x['symbol']} {x['exchange']}")
    elif ev == "wing_hard_reject":
        title, body = ("Wing scan hard-rejected",
                f"{header}\n{reason} | {x['symbol']} {x['exchange']} target ₹{x['target_premium']:.2f}")
    elif ev == "wing_skip":
        title, body = ("Wing attach skipped",
                f"{header}\n{reason} | order #{x['parent_order_id']} {x['symbol']} {x['exchange']}")
    elif ev == "wing_offset_skip":
        title, body = ("Wing offset attach skipped",
                f"{header}\n{reason} | order #{x['parent_order_id']} {x['symbol']} {x['exchange']}")
    else:
        # Fallback dumps the whole `extra` dict raw — may embed an `account`
        # key or an account-shaped code inside a nested value; scrub the
        # stringified dump too.
        title, body = "Template attach", f"{header}\n{mask_account_in_text(f'{x}')}"
    return title, body, body


def _render_order_failure(rec: dict) -> tuple:
    """A live order was rejected or failed to place.

    2026-10 plain-text reversal: `order_failure_messages()` now builds a
    tag-free `tg_body`, so it is used directly for BOTH the ntfy and
    telegram slots — `_html_to_plain` is no longer called here. Running
    it on already-plain text would wrongly strip any literal `<...>` the
    raw broker error text happens to contain (e.g. "Insufficient funds
    <x>" from a broker's own rejection message)."""
    from backend.shared.helpers.alert_utils import order_failure_messages
    x = rec.get("extra") or {}
    tg_body, subject, email_body = order_failure_messages(
        masked=x["masked"], symbol=x["symbol"], exchange=x["exchange"], side=x["side"],
        qty=x["qty"], mode=x["mode"], source=x["source"], error=x["error"],
        suppressed_count=x["suppressed_count"], ist_disp=x["ist_disp"],
        agent_id=x.get("agent_id"), agent_name=x.get("agent_name"),
    )
    return f"Order Rejected: {x['symbol']} {x['side']}", tg_body, tg_body, (subject, email_body)


def _template_guard_message(*, template_slug, applies_to, reason, parent_order_id, parent_side,
                            parent_qty, parent_symbol, parent_fill_price, parent_account,
                            ist_label, agent_id: "int | None" = None) -> str:
    """Plain-text body of the template guard alert.

    Moved verbatim from `backend.api.algo.template_attach.template_guard_message`
    (Bracket/Template-GTT removal, T3.1, 2026-11) so this renderer stays
    structurally complete after that module's deletion — nothing produces
    a `template_guard` alert_event anymore (its one producer,
    `template_attach._fire_guard_alert`, was deleted with it), so this
    renderer is unreachable in practice, but is kept intact rather than
    stripped to avoid a cascade into `SEEDED_AGENTS`/`ALERT_EVENT_DISPATCH`/
    `SEED_VERSION`/the golden SHA tests/the frontend fixture test."""
    from backend.shared.helpers.utils import mask_account
    from backend.shared.helpers.alert_utils import format_notification_header
    masked_account = mask_account(parent_account) if parent_account else parent_account
    origin_header = format_notification_header(None, agent_id, ist_display=ist_label).splitlines()[0]
    return (
        f"{origin_header}\n"
        f"⚠ Template guard fired — {ist_label}\n\n"
        f"order #{parent_order_id}\n"
        f"{parent_side} {parent_qty} {parent_symbol}\n"
        f"@ ₹{parent_fill_price:.2f}  ({masked_account})\n\n"
        f"template:    {template_slug}\n"
        f"applies_to:  {applies_to}\n"
        f"reason:      {reason}\n\n"
        f"Parent order FILLED. Exits NOT attached.\n"
        f"Arm exits manually if needed.\n\n"
        f"Fix: at /admin/templates, change this template's "
        f"'applies_to' to 'both' or 'buy_option'."
    )


def _render_template_guard(rec: dict) -> tuple:
    """A template exit guard fired (held/released/blocked an exit).

    4th element (email subject, body) added 2026-10 audit fix —
    TEMPLATE_GUARD_AGENT now carries an `email` channel per
    `template_attach.py:_fire_guard_alert`'s own docstring promise
    ("Email lands in the alert inbox — durable record for end-of-day
    review"), which previously had no renderer support for it at all.

    2026-10 plain-text reversal: `template_guard_message()` now returns
    plain text (no `<b>`/`<code>`), used directly for ntfy/telegram with
    no `_html_to_plain` pass. The email body can no longer reuse `tg`
    verbatim as-is — a bare `\\n` doesn't break a line in HTML, and a
    raw `<` in `reason` (e.g. "qty < lot_size") would corrupt the
    markup — so it wraps the ESCAPED plain text in `<pre>`, preserving
    both the line breaks and content.

    2026-12-05 email-consistency fix — returns INNER content only (no
    `<html><body>` of its own); wrapping happens once, in
    `_send_channel`, via `alert_utils._build_email_body()`.
    """
    x = rec.get("extra") or {}
    keys = ("template_slug", "applies_to", "reason", "parent_order_id", "parent_side", "parent_qty",
            "parent_symbol", "parent_fill_price", "parent_account", "ist_label", "agent_id")
    tg = _template_guard_message(**{k: x.get(k) for k in keys})
    title = "Template guard fired"
    email_subject = f"RamboQuant {title}: {x.get('parent_symbol') or ''}"
    email_body = f"<pre style='white-space:pre-wrap;font-family:monospace'>{html.escape(tg)}</pre>"
    return title, tg, tg, (email_subject, email_body)


def _template_attach_fail_message(*, order_id, symbol, account, err_summary, ist_label,
                                   agent_id: "int | None" = None,
                                   placed_untracked_ids: "list | None" = None) -> str:
    """Plain-text body of the template attach failure alert.

    Moved verbatim from
    `backend.api.algo.template_attach.template_attach_fail_message`
    (Bracket/Template-GTT removal, T3.1, 2026-11) — see
    `_template_guard_message`'s docstring above for why this renderer
    is kept intact (now structurally unreachable, since nothing
    produces a `template_attach_fail` alert_event anymore) rather than
    deleted."""
    from backend.shared.helpers.utils import mask_account, mask_account_in_text
    from backend.shared.helpers.alert_utils import format_notification_header
    err_summary_plain = mask_account_in_text(err_summary) or err_summary
    masked_account = mask_account(account) if account else account
    origin_header = format_notification_header(None, agent_id, ist_display=ist_label).splitlines()[0]
    if placed_untracked_ids:
        ids_plain = ", ".join(str(i) for i in placed_untracked_ids)
        footer = (
            f"Exits PLACED at broker (ids {ids_plain}) but NOT recorded — "
            f"OCO/trailing/cancel-on-close won't track them.\n"
            f"Do NOT arm manually; reconcile the broker GTT book."
        )
    else:
        footer = (
            f"Parent order FILLED. Exits NOT attached.\n"
            f"Arm exits manually if needed."
        )
    return (
        f"{origin_header}\n"
        f"⚠ Template attach failed — {ist_label}\n\n"
        f"order #{order_id}\n"
        f"symbol:   {symbol}\n"
        f"account:  {masked_account}\n\n"
        f"errors:   {err_summary_plain}\n\n"
        f"{footer}"
    )


def _render_attach_fail(rec: dict) -> tuple:
    """A template's exit GTTs/wing failed to attach to the filled parent.

    4th element (email subject, body) added 2026-10 audit fix — see
    `_render_template_guard`'s docstring for the rationale (same
    "durable record" promise, same prior gap).

    2026-10 plain-text reversal — same shape as `_render_template_guard`:
    `_template_attach_fail_message()` returns plain text, used directly
    for ntfy/telegram, and the email body wraps the escaped plain text
    in `<pre>` instead of reusing the old `<code>`-tagged HTML string.

    2026-12-05 email-consistency fix — returns INNER content only (no
    `<html><body>` of its own); wrapping happens once, in
    `_send_channel`, via `alert_utils._build_email_body()`."""
    x = rec.get("extra") or {}
    tg = _template_attach_fail_message(order_id=x.get("order_id"), symbol=x.get("symbol"),
                                       account=x.get("account"), err_summary=x.get("err_summary") or "",
                                       ist_label=x.get("ist_label"), agent_id=x.get("agent_id"),
                                       placed_untracked_ids=x.get("placed_untracked_ids"))
    title = "Template attach failed"
    email_subject = f"RamboQuant {title}: {x.get('symbol') or ''}"
    email_body = f"<pre style='white-space:pre-wrap;font-family:monospace'>{html.escape(tg)}</pre>"
    return title, tg, tg, (email_subject, email_body)


def _render_order_correction(rec: dict) -> tuple[str, str, str]:
    """Returns `tg=body` explicitly (2026-11-05 fix — see `_render_fill`'s
    own comment for the bug class).

    2026-10-23 order-poll consolidation — a background corrector
    (the open-order watchdog, the periodic order-poll sweep, or
    postback's non-blocking follow-up verification) found and fixed a
    stuck AlgoOrder row. This firing is itself the signal that some
    live path already failed to do its job on its own — see
    `backend/api/algo/order_poll.py`'s module docstring for exactly
    which callers fire it (deliberately NOT `list_active_chases` or
    the operator-triggered admin reconcile routes).

    Leads with `format_notification_header()` (2026-10-23 "every alert
    leads with its origin" invariant — same convention every other
    order-scoped renderer in this file uses, e.g. `_render_order_failure`
    via `order_failure_messages`) so this renderer doesn't silently skip
    the origin line every other renderer carries. `agent_id` comes from
    the corrected AlgoOrder row itself (`order_poll.py:_opo_postprocess`'s
    `static_agent_id`) — `None` resolves to "manual" via `resolve_origin`,
    same as any other agent-less order."""
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    # 2026-11-06 — "Source: {corrector} triggered manually/by {agent}"
    # replaces the plain "Agent: {origin}" label. The process name is
    # the real background corrector that fixed this row, read from the
    # producer's own `source_name` key (`order_poll.py` derives it from
    # its own `source` field — e.g. "order-poll", "postback-followup",
    # "open-order-watchdog", "chase-backstop" — as plain words, not one
    # of 3 fixed process names, since this renderer's real actor
    # genuinely varies per firing, unlike chase/template-attach's own
    # single subsystem) so the trailing `#<process>` tag (built from the
    # SAME extra dict) can never disagree with the header. `agent_id`
    # threading is unchanged.
    header = format_notification_header(
        None, x.get("agent_id"),
        source_type=x.get("source_type") or "process",
        source_name=x.get("source_name") or (x.get("source") or "order-poll").replace("-", " "),
        trigger_known=_order_scope_trigger_known(x),
    )
    title = f"Order corrected: {x.get('symbol') or ''} #{x.get('algo_order_id')}"
    # 2026-11-08 audit fix (item 8) — the trailing "(source=...)" suffix
    # was dropped: the header's own "Source: {process} ..." line above
    # already names the same corrector, so this was a redundant repeat
    # of the exact same information.
    body = (
        f"{header}\n"
        f"AlgoOrder #{x.get('algo_order_id')} {x.get('masked') or ''} "
        f"{x.get('symbol') or ''} {x.get('exchange') or ''}: "
        f"{x.get('prior_status')} -> {x.get('new_status')}"
    )
    return title, body, body


def _render_mcp_ping(rec: dict) -> tuple[str, str, str]:
    """An MCP tool call performed an audited action (place/cancel/modify/...).

    2026-11-08 audit fix (item 3) — header (identity + timestamp) is now
    built HERE, not by the producer (`lab.py:_mcp_ping()`), matching
    every other renderer's convention (`_render_deploy_sync`,
    `_render_chase_cancel`, etc.): a renderer builds its own header at
    RENDER time (so the timestamp is current at send time, not log
    time), reading `source_type`/`source_name` back out of the record's
    own `extra` dict rather than trusting a producer-pre-built partial
    header. An MCP tool call has no agent concept at all — it's an
    external-client-triggered PROCESS event — so this always classifies
    `source_type="process", source_name="MCP"` (falling back to that
    literal default only if a producer somehow omits it), with
    `trigger_known=_order_scope_trigger_known(x)` so it never fabricates
    "triggered manually/by {agent}" for a record that carries no real
    trigger key at all.

    2026-10 plain-text reversal: `extra["body"]` is plain text — no
    `_html_to_plain` pass, since there is no markup to decode and a raw
    `<`/`>` in the body (unlikely, but not impossible) would otherwise
    be silently stripped."""
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    body_content = x.get("body") or ""
    header = format_notification_header(
        None, None, source_type=x.get("source_type") or "process",
        source_name=x.get("source_name") or "MCP",
        trigger_known=_order_scope_trigger_known(x),
    )
    full = f"{header}\n{body_content}"
    return "MCP", full, full


def _render_deploy_sync(rec: dict) -> tuple[str, str, str]:
    """dev/main branches or their deploy webhooks have drifted out of sync.

    Also registered as the "generic_notice" renderer (see
    `register_renderer("generic_notice")` below) — this function was
    already a pure (title, body) passthrough with no deploy-sync-
    specific logic, so it's reused as-is for the 2026-10 audit fix that
    migrated 5 background.py alert call sites (gtt_asymmetric,
    oco_double_fire, ticker_recovered, ticker_degraded, visitor_report)
    off the deleted `alert_utils._alert_route()` dispatcher onto the
    log-record + event-agent pipeline every other alert in this codebase
    already uses. Kept under its original "deploy_sync" render key too
    so DEPLOY_SYNC_AGENT's own behaviour is unchanged.

    2026-10-23 fix — raw HTML tags leaking into Telegram/ntfy: the
    `extra["body"]` these 5 call sites supply is sometimes genuinely
    HTML-formatted (e.g. `background.py`'s visitor-report send builds
    `f"<b>Visitors</b>\\n{tg_body}"`), but this renderer used to pass it
    straight through as the plain-text `body` tuple slot with no `tg`
    (HTML) slot at all. `_send_channel` (`out[1]`=body, `out[2]`=tg)
    then fed that raw-HTML string into `_send_telegram_info_html`'s
    `tg or f"<b>{html.escape(title)}</b>\\n{html.escape(body)}"`
    fallback — since `tg` was always `None` here, `html.escape(body)`
    double-escaped the already-literal `<b>` tags into `&lt;b&gt;`,
    which Telegram then displayed as literal angle-bracket text instead
    of bold. ntfy (which reads `body` directly, never `tg`) would show
    the same raw tags verbatim for any future generic_notice caller that
    embeds HTML, even though no current call site triggers it on that
    channel.

    2026-10 plain-text reversal (supersedes the `_html_to_plain` fix
    described above) — every real producer (gtt_asymmetric,
    oco_double_fire, ticker_recovered, ticker_degraded,
    deploy_out_of_sync, visitor_report, user_registered, the unrouted
    catch-all) now builds `extra["body"]` as plain text; visitor_report's
    `<b>Visitors...</b>` wrap and `routes/auth.py`'s `html.escape()`'d
    username/email were the last two HTML-shaped producers and are fixed
    at the source. `body` is used directly for both slots — no
    `_html_to_plain` pass, since running that tag-stripping regex over
    text that is genuinely plain (not just "no tags today") risks
    deleting a literal `<`/`>` in real data.
    """
    x = rec.get("extra") or {}
    title = x.get("title") or "Deploy out of sync"
    body = x.get("body") or ""
    # 2026-11-03, operator: "every alert should be generated by an
    # agent... format... driven by tags" — origin line, same as every
    # other renderer. Only added when the producer actually resolved a
    # real identity — NOT built unconditionally via
    # `format_notification_header(None, None)`, which would render
    # "Agent: manual" here. "Manual" means "a human placed this order",
    # a category that doesn't apply to a system/infra alert like
    # ticker-degraded or deploy-out-of-sync; a missing identity stays
    # header-less (the pre-existing behaviour) rather than showing a
    # misleading label.
    #
    # 2026-11-06 (operator SSOT instruction: "the source is process that
    # generated error... keeping the name as agent is not correct") —
    # also fires when the producer set `source_type`/`source_name`
    # instead of (or alongside) a real agent identity — the 8
    # background-process producers with no known trigger (ticker,
    # deploy-sync, GTT reconciler, OCO watcher, visitor report, user
    # registration) all set these now, never a fake-agent lookup.
    # `trigger_known=False` — none of these producers attach a real
    # `agent_id`/`agent_name` at all, so nothing here is ever "triggered
    # manually"/"triggered by {agent}" — a scheduled or autonomous job
    # has no trigger to report.
    agent_name, agent_id = x.get("agent_name"), x.get("agent_id")
    source_type, source_name = x.get("source_type"), x.get("source_name")
    has_agent_identity = bool(agent_name) and agent_id is not None
    has_process_identity = bool(source_type) and bool(source_name)
    if has_agent_identity or has_process_identity:
        from backend.shared.helpers.alert_utils import format_notification_header
        # 2026-11-08 audit fix (item 4) — this used to hardcode
        # `trigger_known=not has_process_identity`, which is always
        # `False` for every real producer of this renderer (all 8 of
        # them always set `source_type`/`source_name`, so
        # `has_process_identity` is always `True`) — correct for them
        # today, by coincidence, since none happens to also attach a
        # real `agent_id`/`agent_name`. But a hardcoded `False` would
        # silently drop a real trigger for any FUTURE producer that
        # sets BOTH a process identity and a real agent/manual trigger
        # (an agent-invoked `generic_notice`-shaped call) — the exact
        # same bug class `_render_market_status` was already fixed for
        # (see that function's own 2026-11-08 comment). Fixed to the
        # same key-presence check every order-scoped renderer uses:
        # a scheduled/autonomous call with no `agent_id`/`agent_name`
        # key at all still correctly shows no trigger; a future
        # agent-invoked call would show "Source: {process} triggered
        # by {agent}"/"triggered manually" instead of being dropped.
        origin_header = format_notification_header(
            agent_name, agent_id, source_type=source_type, source_name=source_name,
            trigger_known=_order_scope_trigger_known(x),
        )
        body = f"{origin_header}\n{body}"
    return title, body, body


def _render_rich_alert(rec: dict) -> tuple:
    """A threshold ('cycle') agent fired — full rich alert table.

    2026-10 plain-text reversal: `dispatch_payload()`'s `telegram_msg` is
    now plain text, used directly for both slots — no `_html_to_plain`.

    `replay_mode` (2026-10-31, operator: "the alerts should show paper
    and simulation mode explicitly ... wire it") — now also read from
    extras and passed through, so a replay-fired rich alert gets the
    [REPLAY] tag + warning banner dispatch_payload now derives, not
    just the mode_tag this call site already pre-computed.

    2026-12-03 per-triggering-agent channel override (operator: "market
    open and close alerts should not reach email") — `_dispatch_agent()`
    resolves THIS renderer's channels from `agent-alert-rich`'s own
    fixed `_PER_SLUG_OVERRIDES` row (telegram+ntfy+email, always), not
    from whichever OTHER cycle agent actually triggered this record —
    this generic multiplexer renders every cycle agent's alert through
    the SAME 4-tuple, so there was previously no way for one cycle
    agent (e.g. `market-preclose-mcx-v2`) to opt out of a channel
    without changing it for every other one sharing this renderer
    (every loss/expiry/market agent in the system). Returning a 5-tuple
    with `out[4]` set lets `_dispatch_agent()` use THAT instead (its
    per-record channel path, `len(out) > 4`) — see that function's own
    comment. Looked up via `alert_routing.override_for_slug()`, keyed on
    the real triggering agent's own `agent_slug` (set unconditionally
    in `agent_engine.py`'s "Agent [...] alert recorded" log call, the
    exact same record this renderer receives). `None` (no row for this
    slug — the overwhelming majority of cycle agents, by design) falls
    straight through to the plain 4-tuple, so every agent WITHOUT an
    explicit opt-out row (every loss/expiry agent included) keeps
    today's exact behavior unchanged.
    """
    from backend.shared.helpers.alert_utils import dispatch_payload
    from backend.api.algo import alert_routing
    x = rec.get("extra") or {}
    p = dispatch_payload("alert", x["ist_display"], x["tg_table"], x["email_table_html"],
                         x["subject_detail"], sim_mode=bool(x.get("sim_mode")),
                         mode_tag=x.get("mode_tag") or "",
                         agent_name=x.get("agent_name"), agent_id=x.get("agent_id"),
                         replay_mode=bool(x.get("replay_mode")))
    base = (p["title"], p["telegram_msg"], p["telegram_msg"], (p["email_subject"], p["email_html"]))
    trig_channels = alert_routing.override_for_slug(x.get("agent_slug"))
    if trig_channels is not None:
        return base + (trig_channels,)
    return base


def _render_summary(rec: dict) -> tuple:
    """Open/close market performance summary. Plain text (2026-10
    reversal) — see `_render_rich_alert`'s docstring.

    2026-10-31 fix (operator: "the alerts should show paper and
    simulation mode explicitly ... base code for all alerts") — used to
    hardcode `sim_mode=False, mode_tag=""` unconditionally, so a summary
    fired by the `send_summary` DSL action inside a sim/replay cycle
    (background.py's own scheduled summary never sets these — always a
    real market-hours cron task) carried no distinguishing tag at all.
    Now reads the real flags `send_summary()` writes into the record's
    extras and lets `dispatch_payload` derive the tag/banner itself.

    2026-11-03 fix (operator: "every alert should be generated by an
    agent... format... driven by tags") — used to call `dispatch_payload`
    with no `agent_name`/`agent_id` at all (docs/reference/alerts.md's old "Deliberate
    exception — agent-less summaries"), so this was the one alert type
    with no "Alert: {name} (#{id})" header. Now reads the real identity
    `send_summary()` writes into the record's extras — the real firing
    agent's identity when sent via the `send_summary` DSL action,
    mirroring `_render_rich_alert`'s own `agent_name`/`agent_id`
    threading exactly.

    2026-11-06 (operator SSOT instruction) — the market-close cron
    task's own summary ("Market summary") is a genuinely un-caused
    scheduled job, not an agent action; `send_summary()` now writes
    `source_type`/`source_name` for that path instead of a fake agent
    id. `None` (neither pair resolved) degrades to the pre-existing
    header-less rendering, same as before this fix.
    """
    from backend.shared.helpers.alert_utils import dispatch_payload
    x = rec.get("extra") or {}
    p = dispatch_payload(x["msg_type"], x["ist_display"], x["tg_table"], x["email_table_html"],
                         x["subject_detail"], sim_mode=bool(x.get("sim_mode")),
                         replay_mode=bool(x.get("replay_mode")),
                         agent_name=x.get("agent_name"), agent_id=x.get("agent_id"),
                         source_type=x.get("source_type"), source_name=x.get("source_name"))
    return p["title"], p["telegram_msg"], p["telegram_msg"], (p["email_subject"], p["email_html"])


def _render_breach(rec: dict) -> tuple:
    """An agent-engine cycle took longer than its breach threshold."""
    x = rec.get("extra") or {}
    return (x.get("agent_name") or "", x.get("ntfy_body") or "", x.get("telegram_body") or "",
            (x.get("email_subject") or "", x.get("email_body") or ""), list(x.get("channels") or []))


def _render_market_status(rec: dict) -> tuple:
    """Daily 05:35 IST NSE/MCX market open-or-closed status report
    (2026-11-03 log+agent conversion of `send_market_status`).

    Plain `(title, body, tg)` passthrough, same shape as
    `_render_deploy_sync` — 2026-11-05 simplification: this used to also
    return a per-record `out[4]` channel list, because Telegram-always/
    ntfy-if-open was content-conditional and `alert_routing.py`'s static
    per-agent resolution couldn't express it. The 2026-11-04 channel-
    routing audit removed that conditionality (the same fixed set —
    log, telegram, email — fires every day now), so
    `MARKET_STATUS_ALERT_AGENT`'s own static `events` list is the SSOT
    for channels again, resolved the normal way by `_dispatch_agent()`.
    Returning a plain 3-tuple (not a 5-tuple with an empty channels
    list) matters: `_dispatch_agent` reads `out[4]` whenever
    `len(out) > 4`, so a stray empty list there would have suppressed
    every channel instead of falling back to `agent_channels`.
    """
    x = rec.get("extra") or {}
    title = x.get("title") or "Market Status"
    body = x.get("body") or ""
    agent_name, agent_id = x.get("agent_name"), x.get("agent_id")
    # 2026-11-06 (operator SSOT instruction) — also fires when the
    # producer sets `source_type`/`source_name` instead of a fake-agent
    # identity (step 4 migration: "Market status report" is a scheduled,
    # autonomous job with no known trigger, so `trigger_known=False`
    # whenever `source_type` applies — see `_render_deploy_sync`'s own
    # comment for why this must be conditional, not unconditional).
    source_type, source_name = x.get("source_type"), x.get("source_name")
    has_agent_identity = bool(agent_name) and agent_id is not None
    has_process_identity = bool(source_type) and bool(source_name)
    if has_agent_identity or has_process_identity:
        from backend.shared.helpers.alert_utils import format_notification_header
        # 2026-11-08 fix (found by the background.py/action_send_market_
        # status.py sibling fix going inert) — this producer ALWAYS sets
        # source_type/source_name, so `has_process_identity` is always
        # True and `trigger_known=not has_process_identity` was always
        # False. That silently dropped a real `agent_id`/`agent_name`
        # the producer DID attach (an agent-invoked `send_market_status()`
        # call) — `_source_extra()` only forwards those keys into
        # `resolve_source()` when `trigger_known=True`. Fixed to the
        # same key-presence check every order-scoped renderer in this
        # file already uses (`_order_scope_trigger_known`): the
        # scheduled cron call (no agent_id/agent_name keys at all) still
        # correctly shows no trigger; an agent-invoked call now shows
        # "Source: Market status report triggered by {agent}".
        origin_header = format_notification_header(
            agent_name, agent_id, source_type=source_type, source_name=source_name,
            trigger_known=_order_scope_trigger_known(x),
        )
        body = f"{origin_header}\n{body}"
    return title, body, body


def _render_agent_close_hold(rec: dict) -> tuple:
    """A newly-staged AGENT_CLOSE hold
    (`actions_live.py:_al_send_agent_close_hold_alert`) — a
    `require_release` agent's `close_position` staged for operator
    review instead of placed live.

    2026-11-08 audit fix (item 4) — the header (identity + timestamp)
    is built HERE now, not by the producer
    (`actions_live.py:_al_agent_close_hold_message`), which used to
    discard the timestamp via `.splitlines()[0]`. This is agent-scoped
    (a `require_release` hold always has a real firing Agent row — the
    `agent_id`/`agent_name` the producer already logs alongside
    `body`), so the header is built unconditionally, same convention as
    `_render_order_cancelled`'s "every order/agent alert always shows
    who" pattern. Channel selection comes from
    `alert_routing.resolve_channels()`'s per-slug override for
    `agent-close-hold-alert`, resolved the normal way by
    `_dispatch_agent()` — not a per-record `out[4]` override (2026-11
    channel-authoring retirement; this alert used to route through the
    now-retired generic `ACTION_NOTIFY_AGENT`/`_render_action_notify`,
    which carried its own hardcoded channel list).
    """
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    title = x.get("title") or "Agent close held"
    header = format_notification_header(x.get("agent_name"), x.get("agent_id"))
    body_content = x.get("body") or ""
    body = f"{header}\n{body_content}"
    return title, body, body


def _render_broker_login_blocked(rec: dict) -> tuple:
    """A broker login cooloff escalated to its own worst tier (F3,
    2026-11-20 incident — ZG0790's Kite login was blocked by a Zerodha
    CAPTCHA challenge for ~8.5 hours). Producer: `backend/brokers/
    connections.py:KiteConnection._attempt_login_with_cooloff()`.

    Dedicated renderer, NOT the generic `generic_notice`
    (`_render_deploy_sync`) — that renderer reads its body from
    `extra["body"]`, which this producer does not set (it is owned by
    the broker layer, a separate parallel change, and carries the real
    Zerodha error text baked into the LOG MESSAGE itself, not a
    separate `body` extra key). Using `generic_notice` here would have
    rendered an empty body with a generic "Deploy out of sync" title —
    confirmed by running the real producer shape through it before this
    fix. `rec["message"]` (the real formatted `%s`-substituted log
    line, via `row_for()`/`tags_for()`) already carries the account,
    the cooloff duration, and the Zerodha error text — it is NOT
    re-masked here, because the central `_AccountMaskFilter`
    (`log_store.py`, wired into `get_logger()`) already masked the
    account code at enqueue time, and `mask_account()` is not
    idempotent (re-masking an already-masked `Z#####` would corrupt it
    further — see docs/reference/broker-conn.md's "Double-mask guard").

    No `agent_id`/`agent_name` in `extra` (a background connection-layer
    process, not an agent action) — `trigger_known=_order_scope_
    trigger_known(x)` resolves to False here, so the header reads
    `Source: Broker login` with no fabricated "triggered..." phrase,
    same convention as `_render_market_status`/`_render_deploy_sync`
    for a genuinely agent-less system/process event.
    """
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    header = format_notification_header(
        x.get("agent_name"), x.get("agent_id"),
        source_type=x.get("source_type") or "process",
        source_name=x.get("source_name") or "Broker login",
        trigger_known=_order_scope_trigger_known(x),
    )
    msg = clean_message(rec.get("message") or "")
    body = f"{header}\n{msg}"
    return "Broker login blocked", body, body


def _render_order_cancelled(rec: dict) -> tuple:
    """A postback CANCELLED alert (2026-11-03 log+agent conversion of
    `orders.py:_opp_send_cancel_alert` — Wave 3, final wave, of the
    alert-agent audit).

    This alert is ORDER-scoped — "who placed this order: manual or
    which agent" is always a meaningful question here (unlike
    `_render_market_status`/`_render_deploy_sync`'s genuinely agent-less
    system/infra events) — so, matching `_render_chase_cancel`/
    `_render_gtt_not_accepted`'s own unconditional pattern,
    `format_notification_header()` is called EVERY time, never gated on
    identity being present: `resolve_origin()` already degrades a
    `None` agent_id to the literal "Agent: manual" line, the system-wide
    invariant that an order alert's origin is never silently omitted
    (2026-10 operator requirement: "make sure it has agent info in the
    beginning... if it is not by agent, add manual").

    2026-11 channel-authoring retirement — this used to return its own
    dynamic `out[4]` channel-override list (the producer embedded a
    hardcoded `extra['channels']` literal). Now a plain passthrough
    tuple, same shape as `_render_market_status`: channel selection
    comes from `alert_routing.resolve_channels()`'s per-slug override
    for `order-cancelled-alert`, resolved the normal way by
    `_dispatch_agent()`. The real routing (urgent ntfy + forced email,
    or dropped entirely) still comes from the SAME
    `extra['action_required']` binary gate
    `_apply_action_required_ntfy_gate`/`_apply_action_required_email_
    gate` already apply to every other action-required alert in this
    codebase.
    """
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    title = x.get("title") or "Order cancelled"
    # 2026-11-06 — "Source: postback triggered manually/by {agent}"
    # replaces the plain "Agent: {origin}" label. The chase-own-requote
    # case never reaches this renderer at all (filtered out at the
    # producer, `orders.py:_opp_send_cancel_alert`), so every firing
    # here genuinely IS a postback-observed cancel. `agent_id`/
    # `agent_name` threading is unchanged. `source_type`/`source_name`
    # are read from the producer's own extra dict, so the trailing
    # `#<process>` tag can never disagree with the header.
    origin_header = format_notification_header(
        x.get("agent_name"), x.get("agent_id"),
        source_type=x.get("source_type") or "process",
        source_name=x.get("source_name") or "postback",
        trigger_known=_order_scope_trigger_known(x),
    )
    body = f"{origin_header}\n{x.get('body') or ''}"
    return title, body, body


def _render_gtt_not_accepted(rec: dict) -> tuple[str, str, str]:
    """A placed GTT was not accepted by the broker (status mismatch).

    Returns `tg=body` explicitly (2026-11-05 fix — see `_render_fill`'s
    own comment for the bug class)."""
    from backend.shared.helpers.date_time_utils import timestamp_display
    from backend.shared.helpers.alert_utils import format_notification_header
    from backend.shared.helpers.utils import mask_account_in_text
    x = rec.get("extra") or {}
    # 2026-11-06 — "Source: template attach triggered manually/by
    # {agent}" replaces the plain "Agent: {origin}" label (this is the
    # same GTT-placement step `partial_gtt` covers, verifying ANY exit
    # leg — TP/SL, not specifically the wing). `agent_id` threading is
    # unchanged. `source_type`/`source_name` are read from the
    # producer's own extra dict (`template_attach.py` sets them
    # alongside `agent_id` on both gtt_not_accepted branches), so the
    # trailing `#<process>` tag can never disagree with the header.
    origin_header = format_notification_header(
        None, x.get('agent_id'), ist_display=timestamp_display(),
        source_type=x.get('source_type') or "process",
        source_name=x.get('source_name') or "template attach",
        trigger_known=_order_scope_trigger_known(x),
    )
    # 2026-10 notification-masking audit: `reason` is free-caller text that
    # can embed a raw broker account code — scrub as defense-in-depth.
    reason = mask_account_in_text(str(x.get('reason'))) if x.get('reason') is not None else x.get('reason')
    body = (
        f"{origin_header}\n"
        f"{x.get('symbol')} {x.get('label')} GTT {x.get('gtt_id')}: {reason}"
    )
    return "GTT not accepted at broker", body, body


def _render_error(rec: dict) -> tuple[str, str, str]:
    """An ERROR+ log line was written somewhere in the app.

    2026-11-06 rebuild (operator: "the source is process that generated
    error... keeping the name as agent is not correct") — this renderer
    is NOT order-scoped (a generic ERROR+ log line, from anywhere in the
    app, rarely carries an `agent_id` in its `extra` dict). Its source
    identity is now the record's own logger name — the PROCESS that
    logged it, not "manual" — derived via `_error_catch_all_extra()`,
    the SAME helper `_agent_tag_line()`/`_agent_pill_html()` use for
    this exact render key, so the header's process name and the
    trailing `#<process>` tag can never disagree. `trigger_known` is
    computed from whether the record's own `extra` actually carries an
    `agent_id`/`agent_name` KEY — almost never true for a bare
    `logger.error()` call, so this renders with no "triggered..."
    phrase at all by default. A future caller that DOES attach a real
    `agent_id` gets a "triggered by {agent}"/"triggered manually"
    phrase for free, via `resolve_source()`'s own branch 1 — never a
    claim that the error was literally caused by a manual order when
    nothing is actually known.

    The log message is the body's only content (operator: "the
    process's own log message is the central message of the alert") —
    the old generic "RamboQuant error" filler line and the separate,
    now-redundant full-logger-name body line are both DROPPED, not
    deferred: the header above already carries the process name.

    2026-11-08 audit fix (item 8) — this used to call
    `format_notification_header()`, keep only its FIRST line
    (`.splitlines()[0]`), then separately compute its own `ts` via a
    second `timestamp_display()` call and splice it back in with an
    extra blank line before the message — the only renderer in this
    file with that stray blank line, and a pointless re-derivation of
    the exact dual-tz string the header function already computes
    internally. Simplified to call the header once and use its FULL
    output (both lines), then append the message with a single `\n`,
    matching every other renderer's convention (e.g.
    `_render_order_correction`)."""
    from backend.shared.helpers.utils import mask_account_in_text
    from backend.shared.helpers.alert_utils import format_notification_header
    x = rec.get("extra") or {}
    name = (rec.get("logger") or "").rsplit(".", 1)[-1] or "unknown"
    has_trigger_key = "agent_id" in x or "agent_name" in x
    msg = clean_message(mask_account_in_text(rec.get("message") or "") or "")
    repeats = rec.get("repeats") or 0
    suffix = f" (+{repeats} repeats)" if repeats else ""
    header = format_notification_header(
        x.get("agent_name"), x.get("agent_id"),
        source_type="error", source_name=name, trigger_known=has_trigger_key,
    )
    body = f"{header}\n{msg}{suffix}"
    return "RamboQuant error", body, body


def _order_scope_trigger_known(x: dict) -> bool:
    """Whether an order-scoped renderer's own `extra` dict genuinely
    carries a trigger KEY (`agent_id` or `agent_name`), not merely a
    non-None VALUE after `.get()` has already collapsed "key absent"
    and "key present but None" into the same thing. Every order-scoped
    renderer passes this to `format_notification_header(...,
    trigger_known=...)` explicitly — `format_notification_header`'s own
    `trigger_known` default (`True`) is correct ONLY for callers that
    always intend "whatever I pass IS the known answer" (every
    pre-existing caller); an order-scoped renderer must instead mirror
    the SAME key-presence check `resolve_source()`/`_agent_tag_line()`
    apply to the record's raw `extra` dict, so a producer that
    genuinely omits both keys renders "no known trigger" in the header
    exactly as it does in the trailing tag — never "triggered manually"
    in one place and no action tag in the other."""
    return "agent_id" in x or "agent_name" in x
