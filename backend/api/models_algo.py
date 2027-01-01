"""
ORM models split from models.py (algo orders, agents, baselines).

Re-exported from backend.api.models (same Base.metadata).
"""

from datetime import date, datetime, time, timezone
from typing import Optional

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, JSON, Numeric, SmallInteger, String, Text, Time, UniqueConstraint, text
from sqlalchemy import event, func, inspect
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column


from backend.api.database import Base




class AlgoOrder(Base):
    __tablename__ = "algo_orders"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    account: Mapped[str]         = mapped_column(String(32), nullable=False)
    symbol: Mapped[str]          = mapped_column(String(64), nullable=False)
    exchange: Mapped[str]        = mapped_column(
        String(8), nullable=False, default="NFO", server_default="NFO",
    )
    transaction_type: Mapped[str] = mapped_column(String(4), nullable=False)  # BUY/SELL
    quantity: Mapped[int]        = mapped_column(Integer, nullable=False)
    # Sprint B (audit #4) — cumulative filled qty across partials.
    # 0 → nothing filled yet. On chase terminal-fill this equals
    # `quantity`. On partial fills it accumulates so downstream
    # readers know how much actually traded vs the unfilled
    # residual. Distinct from `quantity` (the ORIGINAL ask) so the
    # template-attach path can size exit GTTs against the actual
    # filled amount, not over-size.
    filled_quantity: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    # #211 — how much of the fill has reached the strategy lot ledger, and its
    # cost. Written only by `orders_partial_fill.book_row_fill`. NULL only on
    # rows older than the column, until the startup backfill.
    ledger_booked_qty: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=0)
    ledger_booked_value: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=0.0)
    ledger_booked_close: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)  # close or open
    initial_price: Mapped[float] = mapped_column(Numeric(16, 4), nullable=True)
    # Audit fix (M-6) — the chase loop's cancel-and-replace updates
    # the broker's limit price every iteration, but pre-fix the only
    # record was the `detail` text ("chase #2 limit=₹181"). The
    # ChaseCard rendered `initial_price` (the FIRST attempt's price)
    # which read as misleadingly stale after 3 iterations. Now the
    # chase loop writes `current_limit` on every `_sync_algo_order_id`
    # so the UI can show the live re-quoted price. NULL when the
    # chase has never re-quoted (still at initial_price).
    current_limit: Mapped[float] = mapped_column(Numeric(16, 4), nullable=True)
    fill_price: Mapped[float]    = mapped_column(Numeric(16, 4), nullable=True)
    attempts: Mapped[int]        = mapped_column(Integer, nullable=False, default=0)
    slippage: Mapped[float]      = mapped_column(Numeric(16, 4), nullable=True)
    status: Mapped[str]          = mapped_column(String(16), nullable=False, default="OPEN", index=True)
    engine: Mapped[str]          = mapped_column(
        String(16), nullable=False, default="manual", server_default="manual",
    )  # sim/paper/live/replay/shadow/expiry/manual
    mode: Mapped[str]            = mapped_column(String(8), nullable=False, default="live", index=True)  # sim/paper/live/replay/shadow
    # Which agent originated this order. NULL for rows written before this
    # column existed (pre-migration), and for orders whose origin can't be
    # determined (e.g. legacy /place path that predates the manual agent).
    agent_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # Indexed — chase.py terminal events (fill / unfill / chase_failed)
    # query `WHERE broker_order_id = ?` on every real broker fill, and
    # postback handlers in routes/orders.py do the same. Without the
    # index that's a seq-scan on a growing append-only table.
    broker_order_id: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True, index=True,
    )
    # Audit cross-reference — the request UUID stamped by AuditMiddleware
    # for the HTTP request that created this row. Lets /admin/history
    # link each Orders row directly to /admin/audit?request_id=…
    # showing the full forensic context (actor, response status, full
    # path, downstream rows that share the same request). Indexed for
    # the drill-through filter.
    request_id: Mapped[Optional[str]] = mapped_column(
        String(36), nullable=True, index=True,
    )
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    expiry_date: Mapped[Optional[datetime]] = mapped_column(Date, nullable=True)
    # Auto profit-target — set once at order creation; engine arms a child
    # TP order on fill.  Exactly one of target_pct / target_abs is set
    # (or both may be None to opt out of the TP feature).
    target_pct: Mapped[Optional[float]] = mapped_column(Numeric(8, 4), nullable=True)
    target_abs: Mapped[Optional[float]] = mapped_column(Numeric(16, 4), nullable=True)
    # parent_order_id links a take-profit child row back to the originating
    # parent AlgoOrder.  NULL on parent rows; set on every TP child so
    # idempotency checks can skip duplicate TP creation.
    parent_order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    # `template_id` removed (Bracket/Template-GTT removal, T3.6,
    # 2026-11) along with the `order_templates` table it pointed at —
    # HISTORICAL (template pipeline removed, T3.1, 2026-11): it used to be
    # captured at submit time so the postback handler could fire the
    # now-removed `apply_plan_live(template, actual_fill_price)` when
    # the parent flips to FILLED; that pipeline was deleted in T3.1.
    # Parent product code — needed at template-attach time so exit
    # GTTs inherit the right product. NRML for F&O / commodity carry,
    # MIS for intraday equity / F&O, CNC for cash-equity delivery.
    # Without this column the postback handler defaulted every exit
    # leg to NRML, which Kite rejects on MIS equity day-trades after
    # 3:20 PM (auto-square-off) and silently leaves operator with
    # unwanted overnight positions.
    product: Mapped[str] = mapped_column(
        String(8), nullable=False, default="NRML", server_default="NRML",
    )
    # `attached_gtts_json` removed (Bracket/Template-GTT removal, T3.6,
    # 2026-11) — it used to carry the JSON list of {broker, gtt_id,
    # label} dicts returned by the removed `apply_plan_live` after the parent
    # filled; that pipeline was deleted in T3.1.
    # 2026-10-23 chase robustness — JSON list[str] of every broker_order_id
    # this row has ever superseded via cancel-and-replace, oldest-first.
    # Written directly (chase.py:_ch_append_superseded_id) at cancel-confirm
    # time — BEFORE the replacement order is placed — not derived from
    # algo_order_events (that table is a batched, on_full="drop" queue, and
    # misses the rejected_continue/cancelled_continue replacement paths
    # entirely). Authoritative fix for the frontend's duplicate-open-order-
    # card race (OrderBook.svelte already feature-detects this field): by
    # the time a cancel-and-replace's NEW order is visible broker-side, the
    # OLD id is already flagged here. NULL/empty for a never-chased or
    # single-attempt row.
    superseded_broker_order_ids_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # `template_hold_override` removed (Bracket/Template-GTT removal,
    # T3.6, 2026-11) — it used to be a per-ticket override for the
    # template-exit hold gate (True held, False released, None = global
    # switch); that gate (`HoldCategory.TEMPLATE_EXIT`) was removed in
    # T3.1.
    # Hold state for automated orders (see order_hold.py): JSON with category,
    # reason, override, price policy, and held_at. NULL for orders never held.
    hold_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # `template_overrides_json` removed (Bracket/Template-GTT removal,
    # T3.6, 2026-11) — it used to carry per-order template parameter
    # overrides (tp_pct / sl_pct / wing_premium_pct / wing_strike_offset)
    # read back by the postback handler and passed to
    # `apply_template_to_order`; that pipeline was deleted in T3.1.
    # basket_tag groups the legs of a single basket submission.  Carried
    # through to kite.place_order(tag=…) so the broker also groups them.
    basket_tag: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # M11 — intent tag for chase recovery. NULL = normal open order;
    # "close" = position-close chase that must bypass the 50-lot ceiling on recovery.
    intent: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # GTT order ID returned by the broker after GTT placement. Stored so
    # cancellation and status checks can reference the broker's GTT handle
    # without a separate lookup. NULL when no GTT has been placed.
    gtt_order_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )
    filled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # #224: when the order (its chase included) last stopped working or took a
    # late fill. A position book read before this may not show the fill.
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Chase timing fields — written by _sync_algo_order_id on every
    # cancel-and-replace so the chase panel can display a live countdown
    # to the next re-quote. Both are Unix epoch seconds (float). NULL
    # on rows created before this migration and on non-chased orders.
    last_attempt_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    next_attempt_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Configured interval between re-quotes (seconds). Persisted so the
    # UI countdown doesn't need to re-derive it from /admin/settings.
    interval_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Slice 6 — attribution v1. Optional foreign key to strategies.id.
    # Nullable so existing rows (created before the slice 6 deploy)
    # keep validating without a backfill, and so the order-place path
    # can omit it during operator-driven manual entry while the picker
    # UI rolls out. The chase + agent-fire paths populate it from the
    # parent agent's strategy_id (when set) so attribution flows
    # automatically through automated orders. Tightening to NOT NULL
    # happens after slice 7 ships the lot ledger.
    strategy_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("strategies.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    # Sprint 1a (docs/proposals/ORDER_LIFECYCLE_DATA_MODEL.md §2.2/§7.1) —
    # additive schema foundation for the unified order-lifecycle model.
    # All four columns below are nullable, no-default, no-backfill: existing
    # rows simply read NULL. Nothing writes `chase_session_id`/`oco_pair_id`/
    # `algo_id` yet (Sprint 1b+ wiring); `source` and `algo_id` are the only
    # two with any writer at all so far (see settings `compliance.algo_id`
    # and the orders-page audit note on `source`).
    #
    # Orthogonal to the existing `engine` column (sim/paper/live/replay/
    # shadow/expiry/manual) — `source` instead tags WHICH CODE PATH created
    # the row (ticket / basket / agent / chase / template_exit / ...).
    source: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    # Groups chase attempts across cancel-and-replace cycles so a future
    # UI/audit can show "chase session A1 → 3 attempts → filled" without
    # inferring it from timing alone. String (not int) — matches the
    # existing `request_id` UUID-string convention on this same model.
    chase_session_id: Mapped[Optional[str]] = mapped_column(
        String(36), nullable=True, index=True,
    )
    # Self-referencing link for a native two-leg OCO pair (relevant to
    # brokers — e.g. Groww — that need two separate AlgoOrder rows to
    # describe one OCO relationship; Kite/Dhan express OCO as a single
    # native two-leg GTT and don't need this). Added as a plain nullable
    # FK; the proposal calls for the Postgres constraint itself to be
    # added NOT VALID on existing (non-empty) deployments — see
    # `_migrate_algo_orders_sprint1a_columns` in database.py — since a
    # fresh `create_all()` table has no rows to validate against anyway.
    oco_pair_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # SEBI-style algo ID tag. Sourced from the single `compliance.algo_id`
    # DB-backed setting (empty-string placeholder today) — no order-
    # placement code reads/writes this column yet; that wiring is Sprint 1b,
    # gated on `source` tagging being wired up first.
    algo_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    # MCP audit linkage — the request_id (12-hex-char token_hex(6)) minted
    # by backend.api.routes.lab.place_order for its mcp_audit row.
    # Distinct from `request_id` above, which holds the AuditMiddleware
    # HTTP-request UUID and drives the M13 idempotency check — the two
    # are independent identifiers from independent code paths. Lets
    # /admin/research's Audit tab join an mcp_audit row directly to the
    # AlgoOrder it created. Nullable: only set on MCP-sourced tickets
    # (source="mcp"); every other order path leaves this NULL.
    mcp_request_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    # Sprint 22a — which non-live (paper/shadow/sim/replay) `ModeSession`
    # history row was active, system-wide, at the moment this row was
    # written. NULL for a live order, a draft, or any row written while no
    # non-live session was active — including every pre-Sprint-22a row.
    # `ondelete="SET NULL"` — this table has no delete UI today, but a
    # future prune of old `mode_sessions` history must never cascade into
    # deleting the real order rows it merely links back to.
    session_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("mode_sessions.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    # Sprint E (audit #7) — composite (mode, status) index. The trail-
    # stop poller, OCO pair-watcher, and paper recovery all hit
    # `WHERE mode = ? AND status = ?` on every cycle. With only the
    # single-column indexes Postgres uses one and filters in memory;
    # the composite lets it drop straight to the matching rows. ~µs
    # impact on the small dev DB but matters as algo_orders grows.
    __table_args__ = (
        Index("ix_algo_orders_mode_status", "mode", "status"),
        Index("ix_algo_orders_account_symbol", "account", "symbol"),
    )


@event.listens_for(AlgoOrder, "before_insert")
@event.listens_for(AlgoOrder, "before_update")
def _stamp_ended_at(_mapper, _connection, row) -> None:
    """Stamped in the same transaction as the write that ends the row, by any ORM writer."""
    if row.status in ("HELD", "OPEN"):
        return
    attrs = inspect(row).attrs
    if attrs.status.history.has_changes() or attrs.filled_quantity.history.has_changes():
        row.ended_at = datetime.now(timezone.utc)


class AlgoEvent(Base):
    __tablename__ = "algo_events"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    algo_order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    event_type: Mapped[str]      = mapped_column(String(32), nullable=False)
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    timestamp: Mapped[datetime]  = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )


class FoEntryBaseline(Base):
    """Real underlying-market price captured at the moment of an F&O
    (option OR future) fill -- one row per qualifying fill, written by
    `backend/api/algo/entry_baseline.py:schedule_entry_baseline_capture()`
    from the single postback/chase/reconcile choke point
    `orders_postback.py:_pb_write_ledger_fills`.

    Captured on EVERY qualifying live fill regardless of whether it
    opens, adds to, reduces, or closes a position -- there is
    deliberately no "is this the opening fill" filter at write time (see
    the module docstring in `entry_baseline.py` for why). Two
    consumers read this table:

      1. `positions.py:_enrich_model_day_pnl` -- for a same-day-opened
         OPTION leg with no `daily_book` settlement baseline yet, this
         table supplies an entry-session σ-calibration baseline
         (`S_base`/`ltp_base`). Selected at READ time by picking the
         most-recent row for `(account, symbol, session_date=today)`
         whose `side` matches the position's CURRENT qty sign -- this
         one rule excludes a reducing/closing fill (its side is opposite
         the resulting position's sign) with no extra bookkeeping.
      2. `payoff_clip.py` -- for ANY transition frame's day (not just
         today's), overlays the REAL order(s) that caused that frame
         (side/quantity/fill price) instead of the resulting position
         state, and anchors the chart's spot marker to the real
         underlying price at fill time instead of a fabricated
         strike-mean placeholder.

    `underlying_exchange`/`underlying_symbol`/`underlying_price` are
    NULLABLE -- a quote failure, a cold anchor resolution, or the
    staleness guard (a late capture, e.g. from the 5s postback-followup
    or chase-reconcile paths, must never be calibrated against a spot
    fetched long after the real fill) means this fill's own order-shape
    info (side/quantity/fill_price) is still captured and useful for
    consumer 2's order overlay, even with no real spot resolved for
    consumer 1 or the chart's spot marker. For a FUTURES fill the
    future's own `fill_price` IS the underlying reference (this
    codebase's own established convention -- see
    `positions.py:_model_price_futures_leg`'s "a future's basis to spot
    is assumed constant" docstring) -- never a second quote fetch.

    `algo_order_id` is UNIQUE and NULLABLE (nullable added 2026-12,
    reconciliation follow-up below) -- the idempotency key against
    duplicate postback delivery for the LIVE capture path (`INSERT ...
    ON CONFLICT (algo_order_id) DO NOTHING`). `session_date` is derived
    via `expiry_freeze.session_date_of(filled_at)`, never a naive
    `.date()` -- MCX-evening-session-safe, consistent with every other
    "which trading session" question in this codebase.

    **Two independent write paths, two independent idempotency keys
    (2026-12 addition -- `backend/api/algo/entry_baseline_reconcile.py`)**:
    the live postback-triggered capture above only ever sees a fill that
    passed through THIS platform's own order-tracking flow
    (`_pb_write_ledger_fills`). A real, confirmed gap -- 37% of historical
    F&O trades (683 of 1,860) predate the first `AlgoOrder` row ever
    created, and the operator has confirmed trades are still sometimes
    placed manually via the Kite app directly, outside this platform's
    flow, ON AN ONGOING BASIS -- means that gap never closes on its own.
    `entry_baseline_reconcile.py` closes both the one-off historical
    backlog and the ongoing gap with ONE mechanism: it detects real
    POSITION-CHANGE TRANSITIONS (the same day-over-day `daily_book` diff
    `payoff_clip.py:reconstruct_position_timeline()` already performs --
    reused wholesale, never re-implemented) that have no
    `fo_entry_baselines` row yet, and backfills exactly ONE row per
    transition from the Kite tradebook (`broker_pnl_history`), using the
    LAST contributing trade's own timestamp as the capture moment (a
    transition can be composed of several individual fills/orders; this
    deliberately does NOT write one row per raw trade).

      - `algo_order_id` is `NULL` for every reconcile-path row (it has no
        AlgoOrder at all) -- the live path's own `ON CONFLICT
        (algo_order_id) DO NOTHING` idempotency is unaffected: Postgres
        and SQLite both treat every NULL as distinct under a UNIQUE
        constraint, so any number of NULL rows can coexist without
        colliding with each other or with a real `algo_order_id`.
      - `reconcile_key` (nullable, UNIQUE) is the reconcile path's OWN
        idempotency key -- `f"{account}|{symbol}|{session_date.isoformat()}"`,
        the transition's own natural identity (the same triple
        `TimelineFrame`/this table's own lookup index already use), NOT
        `trade_id`. A transition is the unit of work, not a trade -- a
        late-posted trade on a re-sync can change which trade was "last"
        for an ALREADY-captured transition without that transition being
        genuinely new, so `trade_id` must never be the dedup key.
      - `trade_id` (nullable, NOT unique) is purely forensic -- the last
        contributing trade's own id, for traceability only.

    See `entry_baseline_reconcile.py`'s own module docstring for the full
    design (batch pacing, the 25-day window bound vs `payoff_clip.MAX_FRAMES`,
    Kite-only scope, and the historical-spot-resolution degrade rule)."""
    __tablename__ = "fo_entry_baselines"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    algo_order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="CASCADE"), nullable=True,
    )
    account: Mapped[str]  = mapped_column(String(32), nullable=False)
    symbol: Mapped[str]   = mapped_column(String(64), nullable=False)
    exchange: Mapped[str] = mapped_column(String(8), nullable=False)
    side: Mapped[str]     = mapped_column(String(4), nullable=False)  # BUY/SELL
    # Contracts for THIS transition -- never lots. For the live path this
    # is one fill's own traded quantity; for the reconcile path (2026-12)
    # it is the NET signed quantity change (|curr_qty - prev_qty| from the
    # daily_book diff) the transition represents, which may be the sum of
    # several individual trades. Combined with `side` this gives the
    # signed trade size for an order-shaped overlay either way.
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    fill_price: Mapped[float] = mapped_column(Numeric(16, 4), nullable=False)
    underlying_exchange: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    underlying_symbol: Mapped[Optional[str]]   = mapped_column(String(64), nullable=True)
    underlying_price: Mapped[Optional[float]]  = mapped_column(Numeric(16, 4), nullable=True)
    filled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    session_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Which caller captured this fill -- "kite_postback" / "dhan_groww_postback"
    # / "chase_terminal" / "order_truth_reconcile" / "tradebook_reconcile"
    # (2026-12, the day-level backfill/outside-platform-trade mechanism
    # above) -- forensic only.
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    # Forensic only (2026-12) -- the last contributing Kite tradebook
    # trade's own `trade_id` for a reconcile-path row; always NULL for a
    # live-path row (not cheaply available at postback time; see this
    # column's own idempotency note above -- it is NEVER the dedup key).
    trade_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # The reconcile path's OWN idempotency key (2026-12) -- see the class
    # docstring's "Two independent write paths" section. Always NULL for
    # a live-path row.
    reconcile_key: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)

    __table_args__ = (
        UniqueConstraint("algo_order_id", name="uq_fo_entry_baselines_algo_order_id"),
        UniqueConstraint("reconcile_key", name="uq_fo_entry_baselines_reconcile_key"),
        # Backs both consumers' lookups -- `(account, symbol, session_date)`
        # is the shared key shape `entry_baseline.fetch_entry_baseline_rows()`
        # queries on; `side` is filtered in Python (small per-key row count).
        Index(
            "ix_fo_entry_baselines_acct_sym_session",
            "account", "symbol", "session_date",
        ),
    )


class AlgoOrderEvent(Base):
    """Append-only per-order timeline. One row per state transition so
    operators have a full audit trail (placed → chase_modify × N → fill /
    unfill / reject) without overwriting AlgoOrder.detail."""
    __tablename__ = "algo_order_events"

    id: Mapped[int]       = mapped_column(primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ts: Mapped[datetime]  = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    # kind ∈ placed | chase_modify | fill | unfill | reject | cancel |
    #         postback | margin_check | preflight_ok | preflight_block | error
    kind: Mapped[str]     = mapped_column(String(32), nullable=False)
    # Human-readable one-liner: "chase #2 limit=₹181"
    message: Mapped[str]  = mapped_column(String(500), nullable=False, default="")
    # Structured detail (limit, qty, slippage, broker_response, …). Nullable.
    payload_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Sprint 1a (docs/proposals/ORDER_LIFECYCLE_DATA_MODEL.md §2.3) — the
    # broker order id as of THIS event, distinct from the parent AlgoOrder's
    # current `broker_order_id` (which chase's cancel-and-replace mutates
    # over time). Nullable, no backfill: existing event rows read NULL.
    # Nothing writes this yet — additive schema only, Sprint 1b wires it.
    broker_order_id_at_event: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True,
    )


# ---------------------------------------------------------------------------
# Agent Framework — Conditions → Alerts → Actions
# ---------------------------------------------------------------------------

class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    # `slug` is the short, unique, machine-friendly identifier (e.g.
    # "loss-positions-total"). Used in URLs + API paths + condition
    # references. Stable across renames.
    slug: Mapped[str]            = mapped_column(String(64), unique=True, nullable=False, index=True)
    # `name` is the human-readable display name shown in alerts +
    # in the agent list (e.g. "Positions total loss guardrail").
    name: Mapped[str]            = mapped_column(String(128), nullable=False)
    # `long_name` is a structured 3-part descriptor encoding the
    # agent's condition / alert / action profile, separated by ` - `.
    # Example: "positions-total-loss-thresholds - critical-multi - alert-only"
    # Format helps operators scan a long agent list and immediately see
    # what each agent does without expanding the row. Optional for
    # custom agents (the editor surfaces it as a field), required for
    # every built-in agent.
    long_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # cli_source — the raw CLI/text-grammar source an operator authored this
    # agent from, if any (Sprint 1 of the CLI-grammar-authoring effort).
    # NULL for every agent created via the existing form/JSON UI path —
    # purely additive, display-only provenance; nothing reads it yet.
    cli_source: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # group_name — Sprint 7 of the CLI-grammar-authoring effort
    # (`#group=...` directive). Purely organisational metadata for
    # grouping agents on /agents and in the CLI editor — distinct from
    # `topic` below, which has a real execution-time effect (topic-scoped
    # tier suppression). NULL = ungrouped. The attribute is named
    # `group_name` (not `group`) because `GROUP` is a reserved SQL
    # keyword; the API-facing JSON field is still called `group` — see
    # backend/api/routes/agents.py's request/response mapping.
    group_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # Condition tree (AND/OR/NOT with account selection)
    conditions: Mapped[dict]     = mapped_column(JSONB, nullable=False, default=dict)

    # Alert channels
    events: Mapped[list]         = mapped_column(JSONB, nullable=False, default=list)

    # Actions (empty list = alert-only)
    actions: Mapped[list]        = mapped_column(JSONB, nullable=False, default=list)

    # Server-evaluated GIVEN bindings (RamboQL Part 2, 2026-10) — a list
    # of `{"name": str, "expr": str}` dicts, in declaration order, for
    # every OPERATOR-BASED GIVEN binding the CLI compiler produced (a
    # pure-alias binding — bare metric@scope, no operator — never
    # reaches here; it still compiles to client-side AST substitution).
    # Evaluated once per tick, per-agent, by
    # `agent_engine._cycle_evaluate_given_bindings()` — see that
    # function's own docstring. Nullable (additive `ADD COLUMN`
    # migration on an existing table, same convention as `cli_source`/
    # `group_name`/`bracket_config` — no DB-level default, so existing
    # rows read back as `None`). `agent_engine.py`'s own
    # `getattr(agent, 'given', None) or []` already treats `None`
    # exactly like an empty/absent list.
    given: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)

    # Unconditional preamble (grammar-unification plan, 2026-10) — a list
    # of `{"type": "alert", "events": [...]}` or `{"type": <action_type>,
    # "params": {...}}` dicts, in declaration order, for every statement
    # the operator wrote BEFORE `WHEN` (or the whole statement, when
    # there's no `WHEN` at all). Compiled by the frontend's
    # `compilePreambleClause` — see that function's own docstring for the
    # exact shape. NULL/empty for every agent predating this feature
    # (nullable additive `ADD COLUMN`, same convention as `given`/
    # `cli_source`/`group_name` — no DB-level default). Executed by
    # `agent_engine._cycle_run_preamble()`: `log`/`help`/`alert` entries
    # run every poll cycle; every other entry (`order`/`close_position`/
    # `cancel_order`/`bracket`/etc.) fires at most once per agent
    # activation, gated by `preamble_fired_at` below.
    preamble: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)

    # Once-per-activation marker for `preamble`'s side-effecting entries
    # (see `agent_engine._cycle_claim_preamble_activation()`). NULL means
    # "not yet fired since the last real activation" — set to the firing
    # timestamp the first time a side-effecting preamble entry runs after
    # activation, via an atomic conditional UPDATE (claim-then-fire, not
    # fire-then-claim — see that function's own docstring for why).
    # Reset back to NULL by `routes/agents.py:_age_set_status()` only on
    # a genuine inactive/paused -> active transition, never on the
    # internal cooldown->active flip `_cycle_persist_untriggered_state`
    # performs every tick (that is not a real re-activation).
    preamble_fired_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)

    # Windowed (repeating) cooldown-last-fired marker for `preamble`'s
    # `alert`/non-debug `log` entries — see
    # `agent_engine._cycle_preamble_alert_cooldown_ready()`. Deliberately
    # a SEPARATE column from `preamble_fired_at` above, not a reuse of
    # it: `preamble_fired_at` is a permanent "fired once, never again"
    # marker (order/close_position/etc.); this one is a "fired, then
    # eligible again after `cooldown_minutes`" repeating window — sharing
    # one field between those two gating shapes would corrupt one or the
    # other (a repeating alert write would un-claim the once-per-
    # activation marker's `IS NULL` check; a one-time order claim would
    # wrongly seed the alert cooldown's "last fired" clock). NULL means
    # "never fired" (always eligible). Reset to NULL by
    # `routes/agents.py:_age_set_status()` on the same real activation
    # transition that resets `preamble_fired_at`, so a fresh activation
    # alerts immediately rather than inheriting a stale cooldown clock
    # from a PRIOR activation's last alert.
    preamble_alert_last_fired_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)

    # Grammar-unification plan, Design item 0.C (2026-10) — True only
    # when the frontend compiler's `compileAgentStmt` produced this
    # row's `events` from a genuine DO-level `alert(...)` call
    # (`doResult.events.length > 0`), never from a seed/form-UI default
    # channel list. Lets `agent_engine._ae_dispatch_survivor_entry` skip
    # the automatic `_v2_send_rich_alert()` kind/threshold table and let
    # the operator's own explicit alert config fire instead via the
    # normal `events.dispatch()` path — safely, because this flag can
    # only be True for a genuinely new DSL-authored `alert()` call, never
    # retroactively true for any pre-existing seeded/form-authored agent
    # (every `loss-*` builtin ships a non-empty `events` list by seed
    # default, unrelated to any DO `alert(...)` call — see section 7 of
    # `backend/tests/test_agent_preamble_execution.py` for why a bare
    # `bool(agent.events)` check was rejected as the discriminator; a
    # CLAUDE.md entry covering this lands with this item's doc-sync pass).
    # `server_default='false'` so an `ADD COLUMN ... NOT NULL` migration
    # on an existing populated table doesn't fail.
    has_explicit_alert: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default='false')

    # Evaluation config
    scope: Mapped[str]           = mapped_column(String(16), nullable=False, default="per_account")
    schedule: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, default="market_hours")
    cooldown_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=30)

    # Time-of-day gate. When set ("HH:MM" 24-hour IST), the agent only
    # evaluates / fires during a small window around this wall-clock
    # time once per IST date — useful for "fire at 14:30 IST every
    # expiry day" close-position agents, EOD summaries, etc.
    # NULL = no time gate (legacy behaviour — evaluated every tick).
    # Stored as a string so DB doesn't need timezone-aware TIME WITH
    # ZONE handling; engine parses "HH:MM" at evaluation time.
    fire_at_time: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)

    # Per-agent trade routing — paper / live. Consulted by
    # actions._resolve_mode. Prod precedence: HALT > force_paper >
    # trade_mode (live only when trade_mode == 'live', HALT off, no
    # force_paper). Dev ignores it: dev resolves to shadow or paper from
    # the active session. Default seeded from
    # execution.default_agent_trade_mode at create time. The
    # execution.paper_trading_mode flag is not read by _resolve_mode.
    trade_mode: Mapped[str]      = mapped_column(String(8), nullable=False, default="paper")

    # ── Sprint 3 (auto-close-short-option plan) — generic per-agent
    #    hold/release infra, reusable by any future action-firing agent,
    #    not only the one this plan eventually seeds ──────────────────
    #
    # require_release — when True, a `close_position` action fired by
    # THIS agent in LIVE mode (see `_dispatch_live_action`'s hold check
    # in actions.py) is staged as a HELD AlgoOrder
    # (HoldCategory.AGENT_CLOSE) instead of being sent to the broker.
    # `server_default='false'` for the same reason `has_explicit_alert`
    # has one — a `NOT NULL` boolean needs a DDL-level default to
    # `ADD COLUMN` on an already-populated table; every pre-existing
    # row reads back `False` (unchanged behaviour), never `NULL`
    # (no ambiguous tri-state for a safety-relevant switch).
    #
    # release_timeout_minutes — when set (and require_release is True),
    # the staged hold auto-releases this many minutes after it was
    # staged (see order_hold.hold_record's `auto_release_at`). `None`
    # (the default) means "never auto-releases" — stays held until an
    # explicit operator action via /api/orders/held/{id}/release.
    # Nullable, no DB default, matching `priority`'s own convention —
    # `None` is itself a valid, meaningful value here, not "unset".
    #
    # Both columns are DELIBERATELY absent from `update_agent`'s field
    # allow-list (routes/agents.py) and from `_AI_REFINE_WRITABLE_
    # FIELDS` — an ordinary PUT edit or an AI-refine must never be able
    # to silently flip this safety switch. They can only be set at
    # agent-creation time (or by a direct DB/admin action).
    require_release: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default='false')
    release_timeout_minutes: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True)

    # events_operator_edited (audit finding #8, 2026-11-24) — set True
    # the first time an operator PUTs a non-None `events` value for
    # this agent via `update_agent` (routes/agents.py). Read by
    # `_ae_sync_existing_builtin`'s additive events-channel sync
    # (agent_engine.py): that sync used to unconditionally re-add any
    # default channel missing from the stored row, which silently
    # reverted an operator's deliberate channel removal on the next
    # restart. Once this flag is set, the additive sync stops touching
    # this row's `events` at all — same "operator edit wins" principle
    # `conditions`/`cooldown_minutes` already get, applied to `events`.
    # `server_default='false'` for the same reason `has_explicit_alert`
    # has one.
    events_operator_edited: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default='false')

    # Runtime state. `status` ∈ active / inactive / cooldown / completed.
    # `completed` is the terminal state for lifespan-bounded agents
    # (one_shot, n_fires, until_date). Engine skips `completed` rows
    # entirely; operator can re-arm by editing back to active/inactive.
    status: Mapped[str]          = mapped_column(String(16), nullable=False, default="inactive")
    last_triggered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    trigger_count: Mapped[int]   = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Lifespan — controls whether the agent persists or auto-completes.
    # Industry analogue: TradingView's "once" vs "every time" alerts;
    # IBKR's Active vs Triggered. Lets algos spawn one-shot agents
    # (e.g. an expiry-day auto-close that should only fire once) AND
    # operators keep persistent agents (loss alerts, summaries).
    #
    #   "persistent" : default. Active ↔ Cooldown forever until
    #                  operator deactivates.
    #   "one_shot"   : fires ONCE then completes.
    #   "n_fires"    : fires up to lifespan_max_fires times then
    #                  completes (1 = same as one_shot but more
    #                  explicit; >1 = bounded recurring agent).
    #   "until_date" : completes when now >= lifespan_expires_at.
    #                  Useful for "watch this until expiry" agents
    #                  that algos spawn with a known end date.
    schema_version: Mapped[int]  = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    # 'cycle' agents are evaluated each engine tick; 'event' agents match each new log record.
    kind: Mapped[str]            = mapped_column(String(16), nullable=False, default="cycle", server_default=text("'cycle'"))
    # Version of the seeded definition last written to this row. Seeding only rewrites a
    # row when the code's version is newer.
    #
    # `seed_version` alone does NOT make operator edits survive restarts, despite the
    # comment that used to live here — `update_agent()` (routes/agents.py) never bumps
    # this column, so an operator UI edit to a seeded row leaves it at whatever version
    # it was last seeded at. The NEXT time `SEED_VERSION` increments for any unrelated
    # reason, `seed_action()` sees `row.seed_version < current_version` and silently
    # overwrites the operator's edited `conditions`/`events`/`actions` right back to the
    # hardcoded spec (2026-10 fix). `seed_spec_hash` closes that gap: it's a sha256 of
    # the (conditions, events, actions) this code last ACTUALLY WROTE to this row,
    # recomputed against the row's CURRENT content on the next seed attempt — a mismatch
    # means the row diverged from what seeding wrote (an operator edit happened since),
    # and `seed_action()` skips the overwrite instead of discarding it. NULL for every
    # row seeded before this column existed (and for any non-seeded/operator-authored
    # row) — `seed_action()` treats NULL as "no history to compare against", i.e. safe to
    # update, same as today's pre-fix behavior, so this is purely additive for legacy data.
    seed_version: Mapped[int]    = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    seed_spec_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # `priority` — 2026-10 routing-tree plan. A channel-agnostic severity
    # token ("critical"/"urgent"/"high"/"medium"/"info"/"low" — same
    # vocabulary as `_TIER_TO_NTFY_PRIORITY`'s keys, but a DISTINCT column
    # from `tier` above) that `backend/api/algo/alert_routing.py`'s
    # resolver matches on to pick a channel set, for a `kind='event'`
    # agent that has NO per-slug override row in that module's routing
    # table (every one of the 20 seeded agents has an explicit per-slug
    # override, so this column is a forward-looking fallback — a future
    # seeded or operator-authored event agent that doesn't get its own
    # override still resolves to a sane generic channel set via its
    # `priority`). Deliberately NOT reused from `tier`: `tier` already
    # drives topic-scoped suppression for threshold/cycle agents and
    # resolves an ntfy *priority value* for several existing renderers
    # (`_rec_tracked_ntfy_priority`/`_TIER_TO_NTFY_PRIORITY`) — conflating
    # the two would silently change already-pinned golden-test behavior
    # for agents like ERROR_AGENT/RICH_ALERT_AGENT (which carry no `tier`
    # override and must resolve `None`, never a tier-derived default, for
    # ntfy priority). Nullable, no default — `None` resolves through the
    # routing module's own generic-tier fallback ladder, never crashes.
    priority: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # Run order within one evaluation pass: 1 first, 9 last, default 5.
    # Ordering only; unrelated to `priority` (severity word) and `tier`.
    # Never part of the seed spec or seed hash.
    # #224: loss_stop | expiry_close | profit_booking. Decides who may clear
    # whose order; set by the built-in seed or an admin, never through the API.
    order_class: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    run_priority: Mapped[int]    = mapped_column(
        SmallInteger,
        CheckConstraint("run_priority BETWEEN 1 AND 9", name="ck_agents_run_priority"),
        nullable=False, default=5, server_default=text("5"),
    )
    lifespan_type: Mapped[str]   = mapped_column(
        String(16), nullable=False, default="persistent"
    )
    lifespan_max_fires: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    lifespan_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # ── Sprint E (Agent/Bracket/Template unification phase) — Brackets
    #    became `Agent(kind='bracket')` rows ──────────────────────────
    #
    # `legacy_template_id` (a UNIQUE FK to `order_templates.id`) and
    # `bracket_config` (the mirrored TP/SL/Wing JSONB payload) are both
    # removed (Bracket/Template-GTT removal, T3.6, 2026-11) along with
    # the `order_templates` table itself — the stale note that used to
    # live here ("order_templates stays the real FK anchor... kept in
    # place, not dropped, per Sprint E's brief") no longer applies now
    # that Bracket is fully gone. Any pre-existing `kind='bracket'`
    # Agent row is left in place by this removal (not deleted), but
    # carries neither column anymore and is no longer kept in sync with
    # anything, since `backend.api.algo.bracket_registry` (the mirror
    # writer) and `template_attach.load_template_for_slug_or_id` (the
    # live order-fill reader) were both deleted in T3.1.

    # ── Alert hierarchy / noise reduction (Sprint 1, May 2026) ─────────
    #
    # tier   — severity bucket. critical / high / medium / low.
    #          Drives topic-scoped suppression: if a higher-tier agent
    #          fires for the same topic, lower-tier agents are logged
    #          as suppressed and skipped (no push notification).
    # topic  — freeform tag. Agents with the same topic are siblings —
    #          one tier wins, others are suppressed. Operator decides
    #          which agents are "about the same thing"; default
    #          'general' means no topic-suppression.
    # digest_window_sec — stored column only (default 30). No dispatch
    #          buffering is implemented against it; every fire is
    #          dispatched immediately. The UI field was removed.
    tier: Mapped[str]            = mapped_column(
        String(16), nullable=False, default="medium",
    )
    topic: Mapped[str]           = mapped_column(
        String(64), nullable=False, default="general",
    )
    digest_window_sec: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30,
    )

    # ── Debounce (Phase 21) — "fire only when condition holds for N
    #    consecutive minutes." Eliminates spike-driven false positives:
    #    a single tick where pnl_pct dips to -2.1% from a Kite quote
    #    glitch no longer trips a 30-min cooldown.
    #
    #    Semantics:
    #      debounce_minutes = 0 (default) — fire immediately on first
    #                          true evaluation. Backwards-compatible.
    #      debounce_minutes = N — record the timestamp of the FIRST
    #                          true evaluation (in condition_first_true_at);
    #                          on subsequent ticks, fire only when
    #                          (now - first_true_at) ≥ N minutes AND
    #                          condition is still true. ANY false
    #                          evaluation resets first_true_at to NULL.
    #
    #    Industry analogue: Datadog `For:`, Grafana `For:`, CloudWatch
    #    `EvaluationPeriods` — universal in production rule engines.
    debounce_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0,
    )
    condition_first_true_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # ── Phase 22: tagging + quiet hours ─────────────────────────────
    #
    # tags — free-form labels for filtering on /agents. Industry analogue:
    #   Datadog tags, Grafana labels. Empty list = untagged. Operators
    #   can group agents by strategy ("iron-condor", "nifty"), by lifecycle
    #   ("review-q3", "draft"), or anything else. Tags are read on the
    #   /agents page filter chips and via the MCP `list_agents(tag=...)`
    #   path.
    tags: Mapped[list]           = mapped_column(JSONB, nullable=False, default=list)
    # blackout_windows — list of {"start": "HH:MM", "end": "HH:MM"} entries
    #   in IST. When the current wall-clock IST time is INSIDE any window,
    #   the engine skips this agent in run_cycle. Use for "no alerts during
    #   12:00-13:00 lunch" or "muted during scheduled deploy".
    #   Crossing-midnight windows ({"start":"23:00","end":"01:00"}) supported.
    #   Industry analogue: Datadog `mute_until`, PagerDuty maintenance windows,
    #   Grafana silences.
    blackout_windows: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)

    # Owning user (Wave 1/W5 RBAC fix, 2026-12-06) — drives the
    # `manage_own_agents` cap's horizontal scoping: a `trader`-role
    # caller may update/activate/delete, and (absent `disable_any_agent`)
    # deactivate, only an agent they themselves own. Mirrors
    # `Strategy.owner_user_id`'s exact shape (nullable FK to `users.id`,
    # `ON DELETE SET NULL`, indexed for the per-user lookup).
    #
    # NULL = unowned. Set automatically to the creating trader's own
    # user id on `POST /api/agents/` when the caller's role is `trader`
    # (see `routes/agents.py:create_agent`); left NULL for a
    # `designated`-authored agent and for EVERY pre-existing row
    # (migration `_migrate_agents_owner_user_id` in `database.py` adds
    # this column with no backfill). An unowned row — which includes
    # every seeded BUILTIN agent (`is_system=True` cycle rows, and every
    # code-seeded `kind='event'` row — see `_is_builtin_seeded_event_agent`)
    # — is treated the SAME as a row owned by a DIFFERENT trader: a
    # `trader` caller is refused (the safer of the two possible
    # interpretations the migration had to choose between, since the
    # alternative would let any trader edit a firm-wide risk guard).
    # Only `designated` can touch an unowned non-builtin row; a builtin
    # row additionally refuses EVERY `trader`, regardless of ownership,
    # via an explicit defense-in-depth check (`routes/agents.py:
    # _age_check_mutation_auth`) — it never relies on this column alone
    # staying NULL for builtins.
    #
    # `risk` (and `designated`) can additionally DEACTIVATE — never
    # edit/activate/delete — ANY agent regardless of this column, via
    # the separate `disable_any_agent` capability (Wave 1/W5 Part 2).
    owner_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    # Meta
    is_system: Mapped[bool]      = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class AgentEvent(Base):
    __tablename__ = "agent_events"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    # Indexed — alerts/agents/logs pages all filter by agent_id; without
    # the index every page load was a seq-scan on a growing append-only
    # table.
    agent_id: Mapped[int]        = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    event_type: Mapped[str]      = mapped_column(String(32), nullable=False)
    trigger_condition: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The (sim_mode, agent_id, timestamp DESC) composite index in init_db
    # covers every query that previously used a singleton sim_mode index.
    # index=False here so SQLAlchemy's metadata.create_all (new installs)
    # doesn't also create the now-redundant singleton; the composite is
    # created explicitly in init_db regardless.
    sim_mode: Mapped[bool]       = mapped_column(
        Boolean, nullable=False, default=False, index=False,
    )
    # mode — Sprint 18 (D5). The resolved bare execution-mode word
    # (`_resolve_mode()`'s own vocabulary: sim/replay/halt/shadow/paper/
    # live — never "noop", normalized to "live" at the `_log_event()`
    # persistence boundary) — the real mode-identity SSOT going forward,
    # replacing `sim_mode`'s bare boolean, which could only ever say
    # "sim or not" and silently coerced a replay-fired row to
    # `sim_mode=False` (indistinguishable from a genuine live event) with
    # no way to represent paper/shadow/halt at all. `sim_mode` is KEPT
    # (still read by several existing queries/surfaces) — this column is
    # purely additive, never a replacement migration.
    #
    # Nullable: a pre-Sprint-18 row (and any row whose caller genuinely
    # has neither a resolved mode nor sim_mode/replay_mode to fall back
    # on) is left NULL — "unknown", not coerced to a guess. Every read
    # path treats NULL via `COALESCE(mode, CASE WHEN sim_mode THEN
    # 'sim' ELSE 'live' END)` (see `routes/alerts.py`'s
    # `agent_event_mode_filter_expr()`), so a NULL row still resolves to
    # a sensible default: 'sim' if its own `sim_mode` was true, else
    # 'live'. One accepted, permanent residual from this: a pre-Sprint-18
    # REPLAY-fired row was written with `sim_mode=False` and carries no
    # other replay marker in this table — it is indistinguishable from a
    # live row after this migration and will always coalesce to 'live'.
    #
    # No new composite index is added for this column. The read-side
    # predicate (`COALESCE(...) = :mode`) is not sargable against a
    # plain btree index regardless, and every real caller (`routes/
    # alerts.py:alert_history`, `routes/agents.py:get_recent_events`)
    # already bounds the query by `since_dt`/`LIMIT` and/or `agent_id` —
    # the existing `agent_id`/`timestamp` indexes (and the
    # `ix_agent_events_simmode_agent_ts` composite, still used by the
    # exact `sim_mode`-only queries that predate this column) already
    # keep those bounded scans cheap. Revisit if `agent_events`' own
    # per-day row growth makes a `mode`-keyed full scan measurable.
    mode: Mapped[Optional[str]]  = mapped_column(String(8), nullable=True)
    # Sprint 22a — same `ModeSession` linkage as `AlgoOrder.session_id`
    # (see that column's own comment for the full rationale). NULL for a
    # live-fired event, or any event fired while no non-live session was
    # active — including every pre-Sprint-22a row.
    session_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("mode_sessions.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # Indexed — every list query orders by timestamp DESC and most filter
    # by a recent time range.
    timestamp: Mapped[datetime]  = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )
