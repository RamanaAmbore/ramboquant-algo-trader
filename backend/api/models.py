"""
SQLAlchemy ORM models — user and partner management.
"""

import secrets as _secrets
from datetime import date, datetime, time, timezone
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, JSON, Numeric, String, Text, Time, UniqueConstraint, text
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column


def _gen_account_id() -> str:
    """Generate a unique account key like rambo-a3f8b2."""
    return f"rambo-{_secrets.token_hex(3)}"

from backend.api.database import Base


class User(Base):
    __tablename__ = "users"

    # ── Identity ──────────────────────────────────────────────────────────────
    id: Mapped[int]             = mapped_column(primary_key=True, autoincrement=True)
    account_id: Mapped[str]     = mapped_column(String(16), unique=True, nullable=False, default=_gen_account_id, index=True)
    username: Mapped[str]       = mapped_column(String(64), unique=True, nullable=False, index=True)
    password_hash: Mapped[str]  = mapped_column(Text, nullable=False)
    # Role tiers — single source of truth for privilege. Canonical 5:
    # designated / trader / risk / admin / partner (+ demo synthetic).
    # 'designated' = firm owner; 'admin' = operational support;
    # 'partner' = LP read-only (default for self-registration).
    # See backend/api/rbac.py for the cap matrix.
    role: Mapped[str]           = mapped_column(String(32), nullable=False, default="partner")
    display_name: Mapped[str]   = mapped_column(String(128), nullable=False, default="")
    email: Mapped[Optional[str]]       = mapped_column(String(128), nullable=True)
    phone: Mapped[Optional[str]]       = mapped_column(String(20), nullable=True)

    # ── KYC / compliance ──────────────────────────────────────────────────────
    pan: Mapped[Optional[str]]         = mapped_column(String(10), nullable=True)   # Indian PAN
    aadhaar_last4: Mapped[Optional[str]] = mapped_column(String(4), nullable=True)  # last 4 digits only
    date_of_birth: Mapped[Optional[datetime]] = mapped_column(Date, nullable=True)
    kyc_verified: Mapped[bool]  = mapped_column(Boolean, nullable=False, default=False)

    # ── Address ───────────────────────────────────────────────────────────────
    address_line1: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    address_line2: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    city: Mapped[Optional[str]]          = mapped_column(String(64), nullable=True)
    state: Mapped[Optional[str]]         = mapped_column(String(64), nullable=True)
    pincode: Mapped[Optional[str]]       = mapped_column(String(10), nullable=True)

    # ── Investment / partnership ───────────────────────────────────────────────
    contribution: Mapped[float] = mapped_column(Numeric(16, 4), nullable=False, default=0.0)
    contribution_date: Mapped[Optional[datetime]] = mapped_column(Date, nullable=True)
    share_pct: Mapped[float]    = mapped_column(Numeric(8, 4), nullable=False, default=0.0)

    # ── Bank details (for payouts) ────────────────────────────────────────────
    bank_name: Mapped[Optional[str]]     = mapped_column(String(128), nullable=True)
    bank_account: Mapped[Optional[str]]  = mapped_column(String(32), nullable=True)
    bank_ifsc: Mapped[Optional[str]]     = mapped_column(String(16), nullable=True)

    # ── Nominee ───────────────────────────────────────────────────────────────
    nominee_name: Mapped[Optional[str]]     = mapped_column(String(128), nullable=True)
    nominee_relation: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    nominee_phone: Mapped[Optional[str]]    = mapped_column(String(20), nullable=True)

    # ── Status ────────────────────────────────────────────────────────────────
    is_approved: Mapped[bool]   = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool]     = mapped_column(Boolean, nullable=False, default=True)
    # Per-admin opt-in for getting platform alerts (loss thresholds,
    # market summaries, agent fires, deploy notifications).
    #   - designated rows always receive alerts (this flag is ignored
    #     for them; designated email is broadcast on every event).
    #   - admin rows receive alerts only when this is True.
    #   - partner rows never receive alerts.
    receive_alerts: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Set when an admin/designated resets the user's password via the
    # /admin/users/{u}/reset-password endpoint. The user is forced to
    # set their own password on next login (admin-supplied passwords
    # are throwaway). Cleared by /api/auth/change-password.
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Email verification — required before admin can flip is_approved=True
    # for self-registered users. Populated when /api/auth/verify-email
    # consumes a one-time token.
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # token_version — every JWT carries the value at issue time; admin_guard
    # re-checks DB vs token. Bumping this column invalidates every live JWT
    # for the user. Used by the Suspend / Terminate / Reset Password actions
    # so a force-logout takes effect on the next request.
    token_version: Mapped[int]  = mapped_column(Integer, nullable=False, default=1)
    # Suspension — reversible. Set when admin clicks Suspend; cleared on
    # Reinstate. While suspended, login is blocked AND existing JWTs are
    # invalidated via the token_version bump on the same write.
    suspended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Termination — terminal state, not reversible from the UI. Sets
    # is_active=False and records the wall-clock time. Distinct from a
    # rejected (never-approved) row so the operator can audit the difference.
    terminated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    join_date: Mapped[Optional[datetime]] = mapped_column(Date, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # admin notes

    # ── RBAC scoping (slice 5) ────────────────────────────────────────────────
    # Per-user horizontal scope. Sits ON TOP of the capability matrix:
    # the cap decides "can role X do action Y?", these decide "on which
    # accounts / strategies?". Empty list means "no explicit scope" —
    # designated / risk / admin / partner / demo treat empty as ALL
    # (those roles are firm-wide by design); trader treats empty as
    # NONE (fail-safe — a freshly-assigned trader sees nothing until
    # designated grants accounts explicitly).
    #
    # Stored as JSONB rather than ARRAY for two reasons:
    #   1) avoids an Alembic-style migration in a non-Alembic codebase
    #      (the rest of this app uses JSONB exclusively for list-shaped
    #      data; matches existing convention).
    #   2) trivially extends to richer per-account metadata later
    #      (limits, can_trade_options, etc.) without another column.
    assigned_accounts: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]",
    )
    assigned_strategies: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]",
    )
    # SEBI Cat-III compliance flag. Orthogonal to `role` — the legal
    # designation of compliance officer is a real-world title that can
    # overlap with any role (often risk or admin, sometimes designated). The
    # flag surfaces in the audit UI + future operator-attestation forms
    # without complicating the role enum. NULL = not designated.
    compliance_designated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
    )

    # ── Timestamps ────────────────────────────────────────────────────────────
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Impersonation — admin / designated views the platform as a partner
# ---------------------------------------------------------------------------

class ImpersonationEvent(Base):
    """
    Audit row for every impersonation start + end. An actor (admin or
    designated) starts impersonating a target via POST /api/auth/
    impersonate/{target_username}; the row is created at start with
    `ended_at = NULL`. POST /api/auth/stop-impersonate (or token
    expiry, currently 30 min TTL) fills `ended_at` + `end_reason`.

    Write endpoints triggered under an impersonation JWT emit
    WARNING-level logs with `imp_by` so the forensic trail outside this
    table is complete (writes themselves persist via their normal
    audit rows — orders, agent events, settings — but the imp_by
    annotation links them back to the impersonator).
    """
    __tablename__ = "impersonation_events"

    id:                Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    actor_username:    Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_role_at_time: Mapped[str] = mapped_column(String(32), nullable=False)
    target_username:   Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_role_at_time: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at:        Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    # NULL while session is active. Set on POST /stop-impersonate, on
    # token expiry detection, or on revoke (admin Suspend / Terminate).
    ended_at:          Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # 'stopped' | 'expired' | 'revoked' — populated when ended_at is set.
    end_reason:        Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


# ---------------------------------------------------------------------------
# Auth — short-lived tokens for email verification + password reset
# ---------------------------------------------------------------------------

class MonthlyStatement(Base):
    """
    Audit row for the monthly auto-emailed LP statement. One row per
    (user, period_year, period_month). The unique constraint is the
    idempotency guarantee — the daily background task only generates
    + sends when no row exists, then INSERTs on success. A duplicate
    INSERT (from a race or a redundant trigger) blocks at the DB
    level so an LP never receives two copies of the same statement.

    `sent_at IS NULL AND error IS NOT NULL` indicates a failed send
    (SMTP error, PDF render failure, etc.); admin can inspect from
    /admin and trigger a retry — failed rows can be deleted so the
    daily task picks up the period again on the next wake.

    `recipients_json` is the list of email addresses we actually
    delivered to (snapshot at send time so if the LP later changes
    their email, the audit log still shows where we sent the
    statement). PDF bytes are NOT stored — the renderer is stateless
    and we can recompute any historical statement on demand.
    """
    __tablename__ = "monthly_statements"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "period_year", "period_month",
            name="uq_monthly_statements_user_period",
        ),
    )

    id:              Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id:         Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    period_year:     Mapped[int] = mapped_column(Integer, nullable=False)
    period_month:    Mapped[int] = mapped_column(Integer, nullable=False)
    generated_at:    Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    sent_at:         Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    recipients_json: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    pdf_size_bytes:  Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    error:           Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class InvestorEvent(Base):
    """
    Subscription / redemption event for an LP. One row per capital
    movement; the operator logs these as they happen.

    Today this is a passive log — NAV slice math still uses
    `User.share_pct × firm_nav` (the v1 static-share model). The
    next slice switches the NAV computation to consume these
    events via the standard fund-accounting units model:

        units_held(user)   = sum(units_delta for user's events)
        nav_per_unit(today) = current_firm_nav / sum(units_held across LPs)
        slice(user, today) = units_held × nav_per_unit
        pnl(user, today)   = slice - (sum(subscriptions) - sum(redemptions))

    Industry analog: Carta partnership unit register, CAMSonline
    mutual-fund units, SS&C subscription/redemption journal.

    Units math:
    - Subscription: `units_delta = amount / nav_per_unit` (positive)
    - Redemption:   `units_delta = -amount / nav_per_unit` (negative)
    - Operator supplies amount + nav_per_unit; backend computes the
      delta + sign. Idempotency relies on the operator NOT re-
      submitting; no DB-level unique key since legitimate same-day
      same-amount events are possible (rare but valid).

    Exception — bootstrap: `ensure_user_bootstrap` is a check-then-
    insert that two concurrent callers (e.g. two LPs loading their
    portals at once) could race, ending with two bootstrap rows for
    the same user. Doubled total_units deflates nav_per_unit fund-
    wide. The partial unique index below forces the DB to reject
    the second insert; the application code is best-effort with
    try/rollback on IntegrityError.
    """
    __tablename__ = "investor_events"
    __table_args__ = (
        Index(
            "uq_investor_events_user_bootstrap",
            "user_id", unique=True,
            postgresql_where=text("event_type = 'bootstrap'"),
        ),
    )

    id:               Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # LP fund-accounting ledger. ondelete=RESTRICT: deleting a user with
    # capital events must be a deliberate operator action (redeem first,
    # then delete) — never a silent cascade. The audit trail is the
    # authoritative record of every rupee the LP put in and pulled out.
    user_id:          Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    # 'subscription' (capital in) | 'redemption' (capital out) |
    # 'bootstrap' (synthetic seed event when migrating an existing
    # LP from the static-share model). Use 'bootstrap' so the
    # operator can tell which rows are real vs auto-generated.
    event_type:       Mapped[str] = mapped_column(String(16), nullable=False)
    event_date:       Mapped[datetime] = mapped_column(Date, nullable=False, index=True)
    # Cash amount in ₹. Always stored as a positive number; the sign
    # of units_delta encodes direction (subscription positive,
    # redemption negative).
    amount:           Mapped[float] = mapped_column(Numeric(16, 4), nullable=False)
    # NAV per unit at the time of the event. Operator-supplied at
    # the event date so historical events can be backdated with the
    # correct per-unit value (read from the NavDaily curve on the
    # event date).
    nav_per_unit:     Mapped[float] = mapped_column(Numeric(16, 4), nullable=False)
    # Signed units delta — positive for subscription, negative for
    # redemption. Computed at insert time as ±amount/nav_per_unit;
    # stored explicitly so reads don't re-derive on every call.
    units_delta:      Mapped[float] = mapped_column(Numeric(12, 4), nullable=False)
    note:             Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by:       Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    created_at:       Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class InvestorToken(Base):
    """
    Long-lived, revocable, public URL token for LP-facing investor
    portal access. The token IS the credential — anyone holding the
    URL `/investor/<token>` reads the LP's NAV slice + history.
    Operator mints from `/admin/users/{id}/investor-token`, then
    forwards the URL to the LP (email / WhatsApp); no LP login.

    Revocation: set `revoked_at`. Once non-null the token is dead;
    next visit returns 401. Re-issue by minting a new row (the old
    row stays for the audit trail).

    Expiry: 90-day default. Operator picks at mint time; longer is
    fine for trusted LPs. Each visit bumps `visit_count` +
    `last_visit_at` so the operator can see "this LP last looked at
    statements 3 weeks ago" from the admin UI.

    Industry analog: Carta investor portal magic-link, SS&C / GP-
    Link share-class URLs, Yieldstreet's LP-specific URL slugs.
    """
    __tablename__ = "investor_tokens"

    id:            Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # Investor URL tokens are credentials. CASCADE on user delete — the
    # token no longer has a holder and a stale URL should die with them.
    user_id:       Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # 32-byte secrets.token_hex → 64-char string. Stored raw (same
    # convention as AuthToken) — the token is the URL slug, not a
    # password; hashing would just complicate revoke + lookup
    # without adding security since possession of the URL == access.
    token:         Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at:    Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at:    Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_visit_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    visit_count:   Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Admin-supplied label, e.g. "Mailed to LP via WhatsApp 2026-06-23"
    note:          Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Audit: which admin minted this token. Nullable so a self-mint
    # via /admin won't break if the originator has been deleted
    # later.
    created_by:    Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    created_at:    Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class AuthToken(Base):
    """
    One-time token for email verification + password reset. Single table
    with a `purpose` discriminator so we don't carry two near-identical
    schemas. Tokens are 32-byte secrets, hex-encoded, single-use, with a
    short TTL (60 min default for verify, 30 min for reset).
    """
    __tablename__ = "auth_tokens"

    id:         Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # One-time verify / reset tokens. Ephemeral by design — CASCADE on
    # user delete tears the row down with the user (no orphan rows).
    user_id:    Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    purpose:    Mapped[str] = mapped_column(String(16), nullable=False)  # 'verify' | 'reset'
    token:      Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at:    Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Watchlist — per-user named symbol groups for monitoring
# ---------------------------------------------------------------------------

class Watchlist(Base):
    """
    Watchlist owned by a single user OR shared globally (is_global=True,
    user_id=None). Operator-created lists are always per-user; the
    canonical 'Pinned' list is global — every user sees it, only
    admin / designated roles can mutate it.
    """
    __tablename__ = "watchlists"
    # The unique constraint allows multiple users to have the same name
    # (e.g. each user's own "test"). For global rows user_id is NULL and
    # the partial index below (created in the seeder) enforces a single
    # global Pinned. Postgres treats NULL as distinct in standard UNIQUE
    # so the (NULL, "Pinned") constraint doesn't collide with itself.
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_watchlist_user_name"),)

    id:         Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # user_id is NULL when the row is global (shared across all users).
    user_id:    Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    name:       Mapped[str] = mapped_column(String(64), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # is_default flags the user's primary watchlist. UI uses this to pick
    # which list a "+ Watch" affordance on /admin/options adds to.
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # is_pinned flags lists whose contents land in the "Pinned" major group
    # on Market Pulse (top of the unified grid).
    is_pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # is_global=True means this row is shared across every user. Only
    # admin / designated roles can mutate it; everyone else reads it.
    is_global: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class WatchlistItem(Base):
    """
    Single symbol inside a watchlist. Market data only — no qty / pnl
    fields; the quotes endpoint fetches LTP / bid / ask / day-change
    on demand via the broker.
    """
    __tablename__ = "watchlist_items"
    __table_args__ = (UniqueConstraint(
        "watchlist_id", "exchange", "tradingsymbol",
        name="uq_watchlist_item_unique",
    ),)

    id:            Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    watchlist_id:  Mapped[int] = mapped_column(
        Integer, ForeignKey("watchlists.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    tradingsymbol: Mapped[str] = mapped_column(String(64), nullable=False)
    exchange:      Mapped[str] = mapped_column(String(8),  nullable=False)
    # Optional operator-supplied display name. Operator can label a
    # tradeable contract (e.g. CRUDEOIL26JUNFUT) with the underlying
    # nickname they actually think in (e.g. "Crude oil"). The raw
    # tradingsymbol still drives quotes / orders; alias only affects
    # display in the watchlist grid + tooltips.
    alias:         Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    sort_order:    Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    added_at:      Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Algo — chase orders and events
# ---------------------------------------------------------------------------
# Strategy — the unit of attribution. Every AlgoOrder + every internal
# lot ledger entry ties back here, so per-strategy P&L can be computed
# without re-deriving the bucket every time. v1 model is intentionally
# thin (id, slug, name, owner, capacity_cap, target_vol, active).
# Subsequent slices add `parent_strategy_id` for sub-strategies and a
# `risk_budget_inr` for the risk officer's allocation view.
# ---------------------------------------------------------------------------

class StrategyLot(Base):
    """One entry in the per-strategy FIFO lot ledger. Opens on a
    BUY fill (long lot) or a SELL fill (short lot) attributed to a
    strategy; closes when a counter-direction fill consumes it via
    `close_lot_fifo()`.

    Why this exists — broker reports NET positions per account, but
    the strategy attribution layer needs the LOT-LEVEL trail so a
    partial close of "100 long + 100 long" cleanly debits the older
    100 in P&L terms. Without the ledger, two strategies sharing the
    same symbol on the same account would have their fills aggregated
    by the broker and the realised-pnl-by-strategy view would be
    mathematically wrong.

    The ledger is the source of truth for per-strategy P&L; the
    Strategy.realised_pnl rollup queries SUM(realized_pnl) here, not
    AlgoOrder.pnl.

    Lifecycle:
      OPEN  — created on fill; remaining_qty == qty.
      PARTIAL — close_lot_fifo consumed some qty; remaining_qty > 0.
      CLOSED — remaining_qty == 0; closed_at + realized_pnl populated.

    Industry analogue: Interactive Brokers' Trader Workstation
    "Tax Lot" ledger; Bloomberg PRM's allocation buckets.
    """
    __tablename__ = "strategy_lots"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    strategy_id: Mapped[int]     = mapped_column(
        Integer, ForeignKey("strategies.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # The AlgoOrder that opened this lot. ON DELETE SET NULL so the
    # operator can delete an order row (rare; audit reasons) without
    # corrupting the ledger.
    open_order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("algo_orders.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # Account + symbol denormalised so the FIFO match query doesn't
    # have to join algo_orders. Indexed for the `(account, symbol)`
    # lookup that `close_lot_fifo()` runs on every closing fill.
    account: Mapped[str]         = mapped_column(String(32), nullable=False)
    symbol: Mapped[str]          = mapped_column(String(64), nullable=False)
    exchange: Mapped[str]        = mapped_column(String(8),  nullable=False)
    # Direction of the lot: 'B' = long (opened via BUY), 'S' = short
    # (opened via SELL). The closing-side direction is implicit (an
    # opposite-side fill closes the lot).
    side: Mapped[str]            = mapped_column(String(1), nullable=False)
    qty: Mapped[int]             = mapped_column(Integer, nullable=False)
    remaining_qty: Mapped[int]   = mapped_column(Integer, nullable=False)
    open_price: Mapped[float]    = mapped_column(Numeric(12, 4), nullable=False)
    # Average closing price across every partial that consumed this
    # lot. NULL while OPEN; weighted-average once any qty closes.
    close_price: Mapped[Optional[float]] = mapped_column(Numeric(12, 4), nullable=True)
    # Cumulative realised pnl across every close against this lot.
    # Stays at 0 while OPEN; sums up the per-partial pnl ((close -
    # open) × qty_closed × sign) as closes happen.
    realized_pnl: Mapped[float]  = mapped_column(
        Numeric(14, 2), nullable=False, default=0.0, server_default="0.0",
    )
    opened_at: Mapped[datetime]  = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    closed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    __table_args__ = (
        # FIFO match query — find the oldest open lot for this
        # (strategy, account, symbol, side). Indexed composite makes
        # this O(log n) instead of O(rows in strategy_lots).
        Index("ix_strategy_lots_open",
              "strategy_id", "account", "symbol", "side", "remaining_qty",
              "opened_at"),
    )


class NavDaily(Base):
    """Daily firm-level NAV snapshot. Written by `_run_nav_compute_once`
    (polled by `_task_post_market_cron`, after the MCX close settles) so the
    day's broker positions + funds are settled.

    NAV calculation (v1, firm-aggregate):

        cash_total      = Σ available_margin + cash across all accounts
        positions_mtm   = Σ quantity × last_price for every open position
                          (long > 0, short < 0 → naturally signed)
        holdings_mtm    = Σ quantity × last_price for every equity holding
        nav             = cash_total + positions_mtm + holdings_mtm

    Stored in ₹ (no normalisation — Cat-III AIF reporting is INR-
    denominated). Unique on `as_of_date` so manual re-runs (operator
    triggers via /admin/exec or background task restart) upsert cleanly.

    Per-investor slicing is a separate slice — this table holds the
    firm-aggregate number; the slice helper combines it with the
    User table's `share_pct` to compute each LP's portion of NAV.

    SEBI Cat-III audit horizon is 8 years — keep this table forever;
    cleanup is unnecessary (~365 rows per year, ~3000 rows lifetime).
    """
    __tablename__ = "nav_daily"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    as_of_date: Mapped[datetime] = mapped_column(Date, nullable=False, unique=True, index=True)
    nav: Mapped[float]           = mapped_column(Numeric(18, 2), nullable=False)
    cash_total: Mapped[float]    = mapped_column(Numeric(18, 2), nullable=False, default=0.0)
    positions_mtm: Mapped[float] = mapped_column(Numeric(18, 2), nullable=False, default=0.0)
    holdings_mtm: Mapped[float]  = mapped_column(Numeric(18, 2), nullable=False, default=0.0)
    # Snapshot of which accounts contributed — JSON list of broker
    # account codes that the daily aggregate covered. Forensic: if
    # an account was offline when the snapshot ran, it's noted here
    # so the row's NAV is interpretable.
    accounts_snapshot: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]",
    )
    # Free-form note (e.g. "broker outage 14:30-15:45 — DH3747 excluded").
    # Operator-editable via /admin/exec → "Manual NAV adjustment" surface
    # (slice 7k).
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class StrategySnapshot(Base):
    """Daily roll-up per strategy. One row per (strategy_id, as_of_date).
    Written by the 15:45 IST background task — captures the day's
    realised + unrealised P&L + open notional so the per-strategy P&L
    chart on /strategies/{slug} can plot a time series without
    re-aggregating the full lot ledger on every page load.

    The snapshot daemon runs at 15:45 IST (5 min after NSE equity
    close) so the day's closes are settled. MCX positions still have
    unrealised exposure overnight; that's captured in the next day's
    snapshot at 15:45 the following day. Acceptable lag for a chart
    that's labelled "EOD" anyway.

    Slice 7a ships the table; slice 7b wires the background task +
    chart UI.
    """
    __tablename__ = "strategy_snapshots"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    strategy_id: Mapped[int]     = mapped_column(
        Integer, ForeignKey("strategies.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    as_of_date: Mapped[datetime] = mapped_column(
        Date, nullable=False, index=True,
    )
    open_lots_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    open_notional:   Mapped[float] = mapped_column(Numeric(18, 2), nullable=False, default=0.0)
    realised_pnl:    Mapped[float] = mapped_column(Numeric(14, 2), nullable=False, default=0.0)
    unrealised_pnl:  Mapped[float] = mapped_column(Numeric(14, 2), nullable=False, default=0.0)
    margin_allocated: Mapped[Optional[float]] = mapped_column(Numeric(14, 2), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("strategy_id", "as_of_date", name="uq_strategy_snap_pair"),
        # ix_strategy_snapshots_date (singleton as_of_date index) was
        # dropped in slice T-8d — the unique constraint on (strategy_id,
        # as_of_date) already covers every point-lookup. DROP in init_db.
    )


class Strategy(Base):
    """A named bucket for attribution. One trader can own multiple
    strategies; orders + lots tie back via `strategy_id`.

    Slug is the operator-facing stable identifier (used in URLs +
    backend audit log filters). Name is the human label that shows
    on dropdowns + P&L surfaces. `owner_user_id` controls who can
    edit the strategy via the cap matrix's `manage_own_strategies`
    cap; the trader user must also have this strategy in their
    `assigned_strategies` list for execution / write privileges.

    Slug uniqueness is firm-wide — a fund has at most one strategy
    called `nifty-mean-reversion`, regardless of owner. Indexed
    lookups by slug from the UI's strategy picker + by owner_user_id
    from the per-user strategy list.
    """
    __tablename__ = "strategies"

    id: Mapped[int]              = mapped_column(primary_key=True, autoincrement=True)
    slug: Mapped[str]            = mapped_column(String(40), unique=True, nullable=False, index=True)
    name: Mapped[str]            = mapped_column(String(120), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Owning user — drives the manage_own_strategies cap check. NULL
    # for firm-managed strategies (admin-only) — every other case
    # carries the trader's user_id.
    owner_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # Notional cap — operator-defined ceiling on open position
    # notional for this strategy. Risk officers use it to enforce
    # per-strategy budgets without touching account-level margin.
    # NULL = no cap.
    capacity_cap_inr: Mapped[Optional[float]] = mapped_column(Numeric(18, 2), nullable=True)
    # Target volatility (annualised, decimal fraction — 0.15 = 15%).
    # Informational for the per-strategy NAV view; used in slice 7's
    # vol-targeting sizing helper. NULL = no target.
    target_volatility: Mapped[Optional[float]] = mapped_column(Numeric(8, 4), nullable=True)
    is_active: Mapped[bool]      = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Mode session — durable history of every non-live (paper/shadow/sim/replay)
# execution-mode session. Sprint 22a.
#
# Deliberately a NEW, separate table — not an extension of `SimRecording`
# (below) or `SimIteration` (below). `SimRecording` is an OPT-IN tick/event
# log for DISPLAY PLAYBACK, written only when `record_mode=True` is passed
# to `SimDriver.start()`, and consumed by `SimReplayDriver` /
# `RecordingsPanel.svelte`, both of which expect every row to carry a real,
# non-trivial `payload`. `SimIteration` is per-iteration metadata for the
# sim multi-run scheduler, already reused verbatim by
# `POST /api/simulator/iterations/{slug}/replay` to re-run a past iteration
# from its own stored `params_json`. Repurposing either table for this
# sprint's narrower need (one row per session: who, which mode, when it
# started/ended, closed via four distinct lifecycle paths) would risk an
# existing reader encountering a payload-less / scenario-less row shape it
# was never built to expect. A new table keeps this sprint's scope
# (lifecycle bookkeeping + `AlgoOrder`/`AgentEvent` traceability) fully
# independent of sim's own replay machinery — explicitly NOT this sprint's
# job (see the S22b follow-on).
#
# One row per `execution.active_session` acquire. Written in
# `routes/execution.py:acquire_mode_session()` (via `_ams_record_history()`)
# right after a successful CAS acquire; `ended_at` is stamped on every one
# of that module's release paths — a normal release, a force takeover
# displacing the prior holder (`end_reason="force_takeover"`), boot-time
# stale-session cleanup (`end_reason="stale_boot_cleanup"`), and — for a
# multi-iteration sim run (`SimDriver.start_run()`) — once for the WHOLE
# run, never once per iteration.
# ---------------------------------------------------------------------------

class ModeSession(Base):
    __tablename__ = "mode_sessions"
    __table_args__ = (
        Index("ix_mode_sessions_started_at", "started_at"),
    )

    id: Mapped[int]         = mapped_column(primary_key=True, autoincrement=True)
    # sim / replay / paper / shadow — never "live" (live has no session
    # concept; `acquire_mode_session()` is only ever called for these four).
    mode: Mapped[str]       = mapped_column(String(8), nullable=False, index=True)
    owner: Mapped[Optional[str]]      = mapped_column(String(64), nullable=True)
    owner_role: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    ended_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    # 'released' | 'force_takeover' | 'stale_boot_cleanup' | 'patch_race_lost'
    # | None (still open — no end stamped yet).
    end_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # The acquiring process's own `execution.BOOT_ID` — lets a future audit
    # distinguish "ended by the same process that started it" from "ended by
    # a DIFFERENT (restarted) process's boot-time stale cleanup".
    boot_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    # Sprint 22b — the full `SimDriver.start()` / `ReplayDriver.start()`
    # kwargs this session was launched with (JSON-safe: dates serialized
    # to ISO strings by the caller before this is populated), so a past
    # sim/replay session can be re-run later via `POST /api/admin/
    # execution/sessions/{id}/replay`. Deliberately `None` for paper and
    # shadow (no scenario/date-range concept to replay — see that
    # route's own docstring) and for a `start_run()`-driven multi-
    # iteration run (which already has its own, separate replay
    # mechanism — `SimIteration.params_json` /
    # `POST /api/simulator/iterations/{slug}/replay` — this column is
    # left `None` there on purpose, never a duplicate store). Also
    # `None` when the acquiring caller's params weren't JSON-safe (see
    # `_insert_mode_session_history()`'s best-effort guard) — a missing
    # value here must never block the acquire that already succeeded.
    #
    # `JSON().with_variant(JSONB(), "postgresql")`, NOT bare `JSONB` —
    # every other JSONB column in this file lives on a table this test
    # suite only ever creates as a hand-rolled sqlite-compatible stand-in
    # (see `test_agent_template_unification.py`'s own comment on `Agent`,
    # and the Sprint 22a test file's hand-rolled `settings` table, for
    # the identical reason). `test_mode_session_history_sprint22a.py`'s
    # own fixture creates the REAL `ModeSession.__table__` directly via
    # `Base.metadata.create_all(tables=[ModeSession.__table__, ...])`
    # against sqlite — bare `postgresql.JSONB` does not compile there
    # (confirmed: `SQLiteTypeCompiler` has no `visit_JSONB`). The
    # generic `JSON` variant renders as sqlite's own native `JSON` type
    # there, and as real `JSONB` on Postgres (the production/migration
    # target — see `_migrate_mode_sessions_start_params()` in
    # `database.py`, which still issues a raw-SQL `JSONB` column for an
    # existing DB).
    start_params: Mapped[Optional[dict]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True,
    )
    # Sprint 27 — the end-of-run P&L summary (`backend.api.algo.
    # mode_session_summary.compute_session_summary()`'s own return value:
    # total_pnl_remaining, total_fees, net_pnl_remaining, hung_positions,
    # plus mode-specific extras like sim's own `lifespan_exhausted_agents`
    # / `regime`), stamped at session-close time so a past sim/replay
    # session's summary is visible after the run ends, not just in a live
    # response. `None` for a session still open (`ended_at IS NULL`), for
    # paper/shadow (no run to summarize), and for every pre-Sprint-27 row.
    #
    # Same `JSON().with_variant(JSONB(), "postgresql")` pattern as
    # `start_params` above — NOT bare `JSONB`, for the identical sqlite
    # test-fixture-compatibility reason documented on that column.
    summary: Mapped[Optional[dict]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True,
    )


# ---------------------------------------------------------------------------

# 2026-09-27 audit fix — full terminal-status vocabulary for AlgoOrder.status
# (informational/query use — e.g. "is this row done, one way or another").
# NOT the set used to guard against a late/duplicate status write — see
# ALGO_ORDER_FINAL_STATUSES below for that.
from backend.shared.order_limits import ALGO_ORDER_TERMINAL_STATUSES  # noqa: E402,F401  (single definition, #45)

# The narrower subset of the above from which NO further status write may
# ever be accepted. CANCELLED/CANCEL_FAILED/UNFILLED are deliberately
# EXCLUDED: a cancel can fail or a row can be marked unfilled/cancelled
# while the broker-side order is still resting live (see fac3df18 — chase
# never places a replacement order without confirming the cancel landed,
# precisely because a "failed" cancel can still fill later). A late,
# broker-confirmed FILLED postback arriving after one of these must still
# be applied, or the row is permanently wrong and no TP arm / ledger write
# ever happens for a real fill — a live-money bug, not just a UI staleness
# bug. Only FILLED (can never un-fill) and REJECTED (broker refused the
# order outright, nothing can still happen to it) are truly final. Shared
# by every fill-detection/status-transition write-guard (postback handlers,
# chase's terminal-update); admin reconcile does NOT use this guard — it is
# the repair path that corrects stuck rows from broker truth and must be
# able to write any status. See orders_postback.py:_sync_apply_row_status /
# _pb_apply_status_to_row, chase.py:_chase_apply_terminal_mutation.
from backend.shared.order_limits import ALGO_ORDER_FINAL_STATUSES  # noqa: E402,F401  (single definition, #45)


# Re-exports: models split across sibling modules, all on the same Base.metadata.
from backend.api.models_algo import *  # noqa: F401,F403,E402
from backend.api.models_ops import *  # noqa: F401,F403,E402
from backend.api.models_sys import *  # noqa: F401,F403,E402
