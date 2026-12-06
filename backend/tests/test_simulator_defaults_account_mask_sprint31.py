"""
Sprint 31 (2026-12-06) — execution-mode architecture rework, PLAN.md.

`GET /api/simulator/defaults` (`backend/api/routes/simulator.py`) returned
`available_accounts` — raw, unmasked broker account codes read from
`Connections().conn.keys()` / `list_remote_accounts()` — to ANY authenticated
non-admin role (trader/risk), not just admin. This was flagged, not fixed, as
a candidate follow-up in Sprint 3's own
`test_simulator_rbac_seed_live_mask_sprint3.py` docstring ("the field itself
is still unmasked for those authenticated non-admin roles ... out of this
sprint's explicit scope ... flagged as a candidate follow-up, not fixed
here").

Fix: every code in `available_accounts` is now masked via the same
`mask_account()` helper Sprint 3 already used for `/seed-live`'s manifest
(`SimDriver._sd_build_live_manifest()`), applied inline in the `/defaults`
handler's existing `try` block (`backend/api/routes/simulator.py`).

Masking applies UNIVERSALLY — admin included, not just non-admin — mirroring
`/seed-live`'s own behaviour (its masking happens in
`_sd_build_live_manifest()` regardless of which allowed role called it; see
Sprint 3's `test_admin_passes_seed_live_guard`, which still gets a masked
response). No evidence was found that admin specifically needs the raw codes
for anything on this route — the UI's Accounts multi-select is populated from
this same masked list going forward (frontend side, out of this sprint's
backend scope).

This file mirrors the shape of
`test_simulator_rbac_seed_live_mask_sprint3.py`'s "E" section (which proves
`/seed-live`'s manifest never carries a raw code) — same precedent, adapted
for `/defaults`.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.shared.helpers.utils import mask_account

_RAW_ACCOUNTS = ["ZG0790", "ZJ6294", "DH3747"]


def _stamping_jwt_guard(role: str):
    """Mirrors the precedent in
    test_simulator_rbac_seed_live_mask_sprint3.py::_stamping_jwt_guard —
    stands in for a real, validly-signed JWT carrying `role`."""
    async def _guard(connection, handler=None):
        connection.state.token_payload = {"role": role, "sub": f"{role}-user", "tv": 1}
    return _guard


def _fake_connections_with_raw_accounts():
    """Stand-in for `Connections()` whose `.conn` dict's keys are the raw
    broker account codes — mirrors the real shape `Connections().conn.keys()`
    returns in `/defaults`'s try block."""
    conn = MagicMock()
    conn.conn = {code: MagicMock() for code in _RAW_ACCOUNTS}
    return conn


class TestSimulatorDefaultsNeverCarriesRawAccountCodes:
    """Full HTTP round trip — the real `/defaults` handler, with only
    `Connections()` mocked (the narrowest seam), for each of the roles this
    route is reachable by."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role", ["trader", "risk", "designated", "admin"])
    async def test_available_accounts_contains_no_raw_codes(self, async_client, role):
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard(role),
        ), patch(
            "backend.brokers.connections.Connections",
            return_value=_fake_connections_with_raw_accounts(),
        ):
            resp = await async_client.get("/api/simulator/defaults")

        assert resp.status_code == 200, (
            f"role={role!r}: /api/simulator/defaults must be reachable "
            f"(got {resp.status_code})"
        )
        body_text = resp.text
        for raw in _RAW_ACCOUNTS:
            assert raw not in body_text, (
                f"role={role!r}: raw account code {raw!r} leaked into the "
                f"/defaults HTTP response body: {body_text!r}"
            )

        payload = resp.json()
        assert payload["available_accounts"], (
            "available_accounts must be non-empty — positive confirmation "
            "masking actually ran, not a vacuous pass from an early-exit"
        )
        expected_masked = sorted({mask_account(a) for a in _RAW_ACCOUNTS})
        assert payload["available_accounts"] == expected_masked

    @pytest.mark.asyncio
    async def test_no_raw_account_substring_survives_anywhere_in_payload(self, async_client):
        """Dedicated structural check — serialises the ENTIRE response body
        (every key, not only `available_accounts`) and confirms no raw
        account substring is anywhere inside it. Same convention as
        test_simulator_rbac_seed_live_mask_sprint3.py's
        test_no_raw_account_substring_survives_in_the_whole_manifest_dict."""
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("trader"),
        ), patch(
            "backend.brokers.connections.Connections",
            return_value=_fake_connections_with_raw_accounts(),
        ):
            resp = await async_client.get("/api/simulator/defaults")

        assert resp.status_code == 200
        serialised = json.dumps(resp.json())
        for raw in _RAW_ACCOUNTS:
            assert raw not in serialised, (
                f"raw account code {raw!r} found somewhere in the "
                f"serialised /defaults response: {serialised!r}"
            )

    @pytest.mark.asyncio
    async def test_empty_connections_produces_empty_accounts_list_not_an_error(
        self, async_client,
    ):
        """Edge case: no broker accounts loaded at all, and the cutover
        branch (`list_remote_accounts()`) also empty — masking must not
        choke on an empty input and the route must still 200."""
        empty_conn = MagicMock()
        empty_conn.conn = {}
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("trader"),
        ), patch(
            "backend.brokers.connections.Connections", return_value=empty_conn,
        ), patch(
            "backend.brokers.client.is_cutover_on", return_value=False,
        ):
            resp = await async_client.get("/api/simulator/defaults")

        assert resp.status_code == 200
        assert resp.json()["available_accounts"] == []

    @pytest.mark.asyncio
    async def test_cutover_branch_accounts_are_also_masked(self, async_client):
        """The conn_service cutover branch (`list_remote_accounts()`) is a
        second source of raw account codes feeding the same field — must be
        masked too, not just the primary `Connections().conn.keys()` path."""
        empty_conn = MagicMock()
        empty_conn.conn = {}
        remote_rows = [{"account": code} for code in _RAW_ACCOUNTS]
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("risk"),
        ), patch(
            "backend.brokers.connections.Connections", return_value=empty_conn,
        ), patch(
            "backend.brokers.client.is_cutover_on", return_value=True,
        ), patch(
            "backend.brokers.client.remote_broker.list_remote_accounts",
            return_value=remote_rows,
        ):
            resp = await async_client.get("/api/simulator/defaults")

        assert resp.status_code == 200
        body_text = resp.text
        for raw in _RAW_ACCOUNTS:
            assert raw not in body_text
        expected_masked = sorted({mask_account(a) for a in _RAW_ACCOUNTS})
        assert resp.json()["available_accounts"] == expected_masked
