"""
Sprint 31 (2026-12-06) — execution-mode architecture rework, PLAN.md.

Masking `GET /api/simulator/defaults`'s `available_accounts` (see the
sibling fix in `test_simulator_defaults_account_mask_sprint31.py`) breaks a
working round trip unless the consuming side is also fixed:

`SimulatorPanel.svelte`'s Accounts multi-select builds its options directly
from `available_accounts` (`iterAvailableAccounts = (d.available_accounts ||
[]).map((a) => ({ value: a, label: a }))`), so the now-MASKED code (e.g.
"Z1####") becomes both the option's value and label. A selection round-trips
back to `POST /api/simulator/start-run`'s `accounts` field, through
`SimDriver.start_run()` → `_iteration_scheduler()` → `start()` →
`_start_resolve_run_params()`, which is the SOLE place `self.accounts` is
ever assigned (confirmed via `grep -n "self\\.accounts\\s*=" driver.py` —
exactly one hit). `self.accounts` then scopes `seed_live(accounts=
self.accounts or None)`, whose `_sd_filter_by_accounts()` compares against
RAW broker account codes read straight off `positions`/`margins`/`holdings`
rows. A masked code never matches a raw one, so without a fix an
account-scoped sim run would silently seed an empty book for every role
that uses the Accounts dropdown — not just non-admin.

Fix: `_start_resolve_run_params()` resolves each incoming account code
through `unmask_account()` (an existing, already-shipped reverse-lookup
helper in `backend/shared/helpers/utils.py`, built for exactly this "a
privileged caller needs the real code back from a masked one" case) before
upper-casing and storing it on `self.accounts`. A masked code resolves to
its real raw code; an already-raw code (e.g. a direct API caller that never
went through the masked dropdown) passes through unchanged, since
`unmask_account()` only matches an already-masked form and degrades to its
input unchanged otherwise.

This file is unit-level, directly against `SimDriver._start_resolve_run_params()`
(the single choke point), isolated from the HTTP/route layer — mirrors the
`fresh_sim_driver` fixture convention in
`test_mode_session_summary_sprint30.py::TestSimDriverBenchmarkPriceSeries`.
"""

from __future__ import annotations

import pytest

from backend.api.algo.sim.driver import SimDriver
from backend.shared.helpers.utils import mask_account, register_accounts


@pytest.fixture
def fresh_sim_driver():
    SimDriver._instance = None
    SimDriver._initialized = False
    drv = SimDriver()
    yield drv
    SimDriver._instance = None
    SimDriver._initialized = False


def _resolve_accounts(drv: SimDriver, accounts) -> list[str]:
    """Drive the real, unmodified `_start_resolve_run_params()` with
    harmless placeholder values for every OTHER parameter, and read back
    the one field under test."""
    drv._start_resolve_run_params(
        scen={}, rate_ms=2000, positions_every_n_ticks=None,
        spread_pct=None, market_state_override=None,
        chase_max_attempts=None, only_agent_ids=None, inputs=None,
        accounts=accounts,
    )
    return drv.accounts


class TestStartResolveRunParamsUnmasksAccountsOnTheWayIn:
    def test_masked_code_resolves_to_the_real_raw_account(self, fresh_sim_driver):
        register_accounts(["ZG0790", "ZJ6294"])
        masked = mask_account("ZG0790")
        assert masked != "ZG0790", "sanity: mask_account must actually mask"

        resolved = _resolve_accounts(fresh_sim_driver, [masked])
        assert resolved == ["ZG0790"]

    def test_multiple_masked_codes_all_resolve(self, fresh_sim_driver):
        register_accounts(["ZG0790", "ZJ6294", "DH3747", "DH6847"])
        masked_codes = [mask_account(a) for a in ("ZG0790", "ZJ6294", "DH3747")]

        resolved = _resolve_accounts(fresh_sim_driver, masked_codes)
        assert sorted(resolved) == sorted(["ZG0790", "ZJ6294", "DH3747"])

    def test_already_raw_code_passes_through_unchanged(self, fresh_sim_driver):
        """A direct API caller that never went through the masked
        dropdown (e.g. a script, or an operator who typed the raw code)
        must be unaffected — `unmask_account()` only matches an
        already-masked form."""
        register_accounts(["ZG0790", "ZJ6294"])

        resolved = _resolve_accounts(fresh_sim_driver, ["ZG0790"])
        assert resolved == ["ZG0790"]

    def test_mixed_masked_and_raw_codes_both_resolve_correctly(self, fresh_sim_driver):
        register_accounts(["ZG0790", "ZJ6294", "DH3747"])
        masked_zg = mask_account("ZG0790")

        resolved = _resolve_accounts(fresh_sim_driver, [masked_zg, "ZJ6294"])
        assert sorted(resolved) == sorted(["ZG0790", "ZJ6294"])

    def test_unresolvable_code_degrades_to_itself_uppercased_not_a_crash(
        self, fresh_sim_driver,
    ):
        """A code that matches nothing in the live registry (e.g. the
        registry hasn't loaded yet, or the account was since removed)
        must never raise — it degrades to its own (uppercased) value,
        same fail-safe behaviour `unmask_account()`'s own docstring
        promises ("never raises, never guesses")."""
        register_accounts(["ZG0790"])

        resolved = _resolve_accounts(fresh_sim_driver, ["not-a-real-code"])
        assert resolved == ["NOT-A-REAL-CODE"]

    def test_empty_and_none_accounts_still_resolve_to_empty_list(self, fresh_sim_driver):
        register_accounts(["ZG0790"])
        assert _resolve_accounts(fresh_sim_driver, None) == []
        assert _resolve_accounts(fresh_sim_driver, []) == []

    def test_resolved_accounts_correctly_scope_sd_filter_by_accounts(
        self, fresh_sim_driver,
    ):
        """End-to-end of the round trip within driver.py: the masked
        code the frontend would have sent, once resolved by
        `_start_resolve_run_params()`, actually matches rows filtered by
        `_sd_filter_by_accounts()` — the same function `seed_live()`
        uses to scope the snapshot."""
        register_accounts(["ZG0790", "ZJ6294"])
        masked_zg = mask_account("ZG0790")

        resolved = _resolve_accounts(fresh_sim_driver, [masked_zg])
        scoped = set(resolved)
        rows = [
            {"account": "ZG0790", "tradingsymbol": "NIFTY"},
            {"account": "ZJ6294", "tradingsymbol": "BANKNIFTY"},
        ]
        filtered = SimDriver._sd_filter_by_accounts(rows, scoped)
        assert filtered == [{"account": "ZG0790", "tradingsymbol": "NIFTY"}]
