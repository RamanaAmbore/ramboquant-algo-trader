"""Admin user-row validators, coercers and field-update helpers.

Extracted verbatim from the routes facade (no behaviour change); the facade re-exports every name.
"""
from litestar.exceptions import HTTPException
from backend.api.models import User


# Roles that bypass the email-verification gate (internal actors).
_INTERNAL_ROLES = ("designated", "trader", "risk", "admin")


# Fields iterated by update_user.
_UPDATABLE_FIELDS = (
    'display_name', 'role', 'receive_alerts', 'email_verified',
    'email', 'phone', 'pan',
    'kyc_verified', 'address_line1', 'address_line2',
    'city', 'state', 'pincode', 'contribution', 'contribution_date',
    'share_pct', 'bank_name', 'bank_account', 'bank_ifsc',
    'nominee_name', 'nominee_relation', 'nominee_phone',
    'join_date', 'notes',
    'assigned_accounts', 'assigned_strategies',
    'compliance_designated',
)


# Sentinel returned by field validators to signal "skip this field".
_SKIP = object()


def _validate_role_field(val: str, allowed_role_change: bool) -> object:
    """Validate + gate the 'role' field.

    Returns the value unchanged when the actor is allowed and the role is valid.
    Returns _SKIP when the actor is not permitted to change the role (silently
    dropped — same semantics as the original ``continue`` in the loop).
    Raises HTTPException(422) when the role value is not in VALID_ROLES.
    """
    if not allowed_role_change:
        return _SKIP
    from backend.api.rbac import VALID_ROLES
    if val not in VALID_ROLES or val == 'demo':
        raise HTTPException(
            status_code=422,
            detail=(
                "role must be one of: "
                + ', '.join(r for r in VALID_ROLES if r != 'demo')
            ),
        )
    return val


def _validate_email_verified_field(val: bool, allowed_role_change: bool, user: "User") -> object:
    """Gate the 'email_verified' field.

    Returns val when the actor is permitted or when the value is unchanged
    (echo-back no-op). Returns _SKIP when a non-designated actor echoes the
    current state back. Raises HTTPException(403) when a non-designated actor
    actually tries to flip the value.
    """
    if allowed_role_change:
        return val
    if bool(val) != bool(user.email_verified):
        raise HTTPException(
            status_code=403,
            detail=(
                "Only designated role can flip email_verified "
                "directly. Use Resend Verification instead."
            ),
        )
    return _SKIP


def _validate_designated_only_field(val: object, allowed_role_change: bool) -> object:
    """Gate fields that require designated authority.

    Returns val when allowed; returns _SKIP otherwise (silently dropped —
    matches the original ``continue`` in the loop; UI hides the inputs too).
    """
    if not allowed_role_change:
        return _SKIP
    return val


def _coerce_assigned_accounts(val: object) -> list[str]:
    """Validate and normalise assigned_accounts list."""
    if not isinstance(val, list) or not all(isinstance(a, str) for a in val):
        raise HTTPException(
            status_code=422,
            detail="assigned_accounts must be a list of broker-account strings",
        )
    return [a.strip().upper() for a in val if a and a.strip()]


def _coerce_assigned_strategies(val: object) -> list[int]:
    """Validate and normalise assigned_strategies list."""
    if not isinstance(val, list):
        raise HTTPException(
            status_code=422,
            detail="assigned_strategies must be a list of strategy ids",
        )
    return [int(s) for s in val if s is not None]


def _coerce_date_str(val: object) -> object:
    """Convert ISO date strings to date objects; pass date objects through."""
    from datetime import date as _dt_date
    return _dt_date.fromisoformat(val) if isinstance(val, str) else val


def _admin_apply_scalar_coercions(field: str, val: object) -> object:
    """Apply post-gate scalar coercions: PAN uppercase + date string conversion."""
    if field == 'pan' and isinstance(val, str):
        val = val.upper()
    if field in ('date_of_birth', 'join_date', 'contribution_date'):
        val = _coerce_date_str(val)
    return val


def _admin_coerce_field_value(
    field: str,
    val: object,
    allowed_role_change: bool,
    user: "User",
) -> object:
    """Apply per-field gate + coercion; returns _SKIP to signal 'skip this field'.

    Extracted from _apply_user_field_updates to keep the loop body simple.
    """
    if field == 'role':
        val = _validate_role_field(val, allowed_role_change)
    elif field == 'email_verified':
        val = _validate_email_verified_field(val, allowed_role_change, user)
    elif field in ('share_pct', 'contribution', 'contribution_date',
                   'assigned_accounts', 'assigned_strategies',
                   'compliance_designated'):
        val = _validate_designated_only_field(val, allowed_role_change)
        if val is not _SKIP:
            if field == 'assigned_accounts':
                val = _coerce_assigned_accounts(val)
            elif field == 'assigned_strategies':
                val = _coerce_assigned_strategies(val)

    if val is _SKIP:
        return _SKIP
    return _admin_apply_scalar_coercions(field, val)


def _admin_resolve_create_role(
    requested: str,
    is_designated: bool,
) -> "tuple[str, float, float]":
    """Compute (eff_role, eff_contribution, eff_share_pct) for create_user.

    Non-designated actors are silently downgraded to 'partner' for any
    privileged-role request; capital fields are zeroed.
    Raises HTTPException(422) when requested role is unknown.
    """
    from backend.api.rbac import VALID_ROLES
    if requested not in VALID_ROLES or requested == 'demo':
        raise HTTPException(
            status_code=422,
            detail=(
                "role must be one of: "
                + ', '.join(r for r in VALID_ROLES if r != 'demo')
            ),
        )
    _PRIVILEGED = ("designated", "trader", "risk", "admin")
    eff_role = requested if is_designated else (
        "partner" if requested in _PRIVILEGED else requested
    )
    return eff_role, 0.0, 0.0  # eff_contribution + eff_share_pct set by caller


def _admin_build_user_row(
    data: "CreateUserRequest",
    eff_role: str,
    eff_contribution: float,
    eff_share_pct: float,
    is_designated: bool,
    password_hash: str,
) -> "User":
    """Construct a User ORM row for create_user.

    admin_vetted: internal roles (trader/risk/admin/designated) are auto-verified;
    a designated actor creating a partner with an email on file is also auto-verified.
    """
    admin_vetted = (
        eff_role in _INTERNAL_ROLES
        or (is_designated and eff_role == "partner" and bool(data.email))
    )
    return User(
        username=data.username,
        password_hash=password_hash,
        role=eff_role,
        display_name=data.display_name or data.username,
        email=data.email or None,
        phone=data.phone or None,
        contribution=eff_contribution,
        share_pct=eff_share_pct,
        is_approved=data.is_approved,
        receive_alerts=data.receive_alerts,
        email_verified=admin_vetted,
    )


def _admin_check_admin_role(
    designated_only: bool,
    admin_self_ok: bool,
    admin_partner_ok: bool,
    is_self: bool,
    target: "User",
) -> None:
    """Permission gates for role='admin'. Raises HTTPException on denial."""
    if designated_only:
        raise HTTPException(status_code=403, detail="Designated-admin access required")
    if admin_self_ok and is_self:
        return
    if admin_partner_ok and target.role == "partner":
        return
    raise HTTPException(
        status_code=403,
        detail="Admin cannot perform this action on this target",
    )


def _apply_user_field_updates(
    user: "User",
    data: "UpdateUserRequest",
    allowed_role_change: bool,
) -> None:
    """Apply all non-None fields from *data* to *user* in-place.

    Each field passes through _admin_coerce_field_value for gating +
    coercion. A return of _SKIP means the field is silently ignored.
    """
    for field in _UPDATABLE_FIELDS:
        val = getattr(data, field, None)
        if val is None:
            continue
        val = _admin_coerce_field_value(field, val, allowed_role_change, user)
        if val is _SKIP:
            continue
        setattr(user, field, val)


def _maybe_bump_token_and_auto_verify(
    user: "User",
    data: "UpdateUserRequest",
    allowed_role_change: bool,
    prior_role: str,
) -> None:
    """Bump token_version on role mutations and auto-verify email when a
    partner is promoted to an internal role."""
    if data.role is not None and allowed_role_change:
        user.token_version = (user.token_version or 1) + 1
        if user.role in _INTERNAL_ROLES and prior_role not in _INTERNAL_ROLES:
            user.email_verified = True
