"""Seeds for the expiry close cycle settings (#110, #111, #112, #114, #116).

These keys were read with in-code defaults only. A row an operator added by
hand was dropped at boot by `_prune_retired_keys`, because the key was in no
seed list. Tuple shape matches SEEDS in settings.py. Defaults here must
equal the in-code defaults (pinned by test_expiry_settings_seeded_2026_12_26).

FOLLOW_DEFAULT_KEYS: the close-schedule keys whose stored value follows a
changed code default while it is still exactly the previous default (the
30 / 10 minute hold schedule, admin 2026-12-26). A value an operator set to
anything else is never touched (`sync_followed_default`).
"""

FOLLOW_DEFAULT_KEYS: frozenset = frozenset({
    "expiry.preclose_alert_before_close_min",
    "expiry.auto_close_before_close_min",
    "expiry.close_hold_minutes",
    "expiry.cycle2_place_before_close_min",
    "expiry.cycle2_hold_minutes",
    "expiry.release_halt_check_before_close_min",
})


def sync_followed_default(row, new_default: str) -> bool:
    """Move `row.value` to `new_default` when the row is one of
    FOLLOW_DEFAULT_KEYS, the code default changed, and the stored value is
    still exactly the previous default. Call BEFORE `default_value` is
    refreshed. Returns True when the value moved."""
    if row.key not in FOLLOW_DEFAULT_KEYS or row.default_value == new_default:
        return False
    if row.value != row.default_value:
        return False  # operator-set: leave alone
    row.value = new_default
    return True


# #127: the close-cycle timing now lives in the expiry close agent's own
# `expiry_close_cycle` params. These keys stay seeded for ONE release so a
# stored value is not pruned and is still read when no single agent is active
# (rollback to the four old agents). Remove them in the release after.
RETIRED_CYCLE_KEYS: frozenset = frozenset({
    "expiry.preclose_alert_before_close_min",
    "expiry.auto_close_before_close_min",
    "expiry.cycle2_place_before_close_min",
    "expiry.cycle2_hold_minutes",
    "expiry.cycle1_chase_tier",
    "expiry.cycle2_chase_tier",
})
RETIRED_NOTE = ("RETIRED (#127): superseded by the expiry close agent's expiry_close_cycle "
                "params; read only when that agent is not active. ")

_MIN = "min"

EXPIRY_SEEDS: list[tuple] = [
    ("expiry", "expiry.close_marketable_attempts", "int", 4,
     "Expiry close chase: how many of the last attempts price through the "
     "touch so the order can fill on a wide book.",
     None, {"min": 1, "max": 10, "step": 1}),
    ("expiry", "expiry.close_max_through_pct", "float", 1.0,
     "Expiry close chase: furthest the final attempts may price beyond the "
     "touch, as % of the price.",
     "%", {"min": 0.0, "max": 10.0, "step": 0.1}),
    ("expiry", "expiry.close_intrinsic_slack_pct", "float", 2.0,
     "Expiry close chase: a SELL is never priced below, and a BUY never "
     "above, intrinsic value by more than this % of intrinsic.",
     "%", {"min": 0.0, "max": 50.0, "step": 0.5}),
    ("expiry", "expiry.close_intrinsic_min_slack_pct", "float", 0.1,
     "Expiry close chase: smallest allowance around intrinsic value, as % "
     "of the underlying price (covers the time value of a near-the-money leg).",
     "%", {"min": 0.0, "max": 5.0, "step": 0.05}),
    ("expiry", "expiry.close_one_sided_max_pct", "float", 5.0,
     "Expiry close chase: furthest the final attempts may price from the "
     "last price when one side of the book is empty, as %.",
     "%", {"min": 0.0, "max": 25.0, "step": 0.5}),
    ("expiry", "expiry.close_hold_minutes", "float", 30.0,
     "Minutes a cycle 1 automatic expiry close is held for review before "
     "it is released to the broker (0 to 60).",
     _MIN, {"min": 0, "max": 60, "step": 1}),
    ("expiry", "expiry.itm_buffer_pct", "float", 0.5,
     "Expiry close: an option this far OUT of the money (% of strike) is "
     "still treated as in the money and closed ('ITM+buffer'). 0 = off.",
     "%", {"min": 0.0, "max": 5.0, "step": 0.05}),
    ("expiry", "expiry.itm_buffer_pct_overrides", "string", "",
     "Per-underlying ITM buffer overrides as JSON, e.g. "
     "{\"GOLD\": 0.3, \"NIFTY\": 0.25}. Blank = use expiry.itm_buffer_pct.",
     None, None),
    ("expiry", "expiry.netting_break_margin_pct", "float", 0.5,
     "Expiry close: warn, from the cycle 2 alert on, when netted MCX legs "
     "would need closing after the underlying moves this far (% of price). "
     "Alert only. 0 = off.",
     "%", {"min": 0.0, "max": 5.0, "step": 0.05}),
    ("expiry", "expiry.preclose_alert_before_close_min", "float", 75.0,
     "Minutes before the market close at which the expiry pre-close alert "
     "agents start (T-75).",
     _MIN, {"min": 5, "max": 240, "step": 5}),
    ("expiry", "expiry.auto_close_before_close_min", "float", 70.0,
     "Minutes before the market close at which the expiry auto-close agents "
     "start scanning and staging closes (T-70).",
     _MIN, {"min": 5, "max": 240, "step": 5}),
    ("expiry", "expiry.cycle2_place_before_close_min", "float", 25.0,
     "Minutes before the market close at which the second expiry close "
     "cycle re-scans and stages what is still open (T-25).",
     _MIN, {"min": 2, "max": 240, "step": 1}),
    ("expiry", "expiry.cycle2_hold_minutes", "float", 10.0,
     "Minutes a cycle 2 expiry close is held for review before it is "
     "released (cycle 1 uses expiry.close_hold_minutes).",
     _MIN, {"min": 0, "max": 30, "step": 1}),
    ("expiry", "expiry.latest_release_before_close_min", "float", 8.0,
     "A cycle 2 expiry close held for review is released no later than "
     "this many minutes before the market close (T-8).",
     _MIN, {"min": 2, "max": 30, "step": 1}),
    ("expiry", "expiry.freeze_qty_by_underlying", "string", "{}",
     "Freeze quantity per underlying as a JSON object, e.g. {\"NIFTY\": 1800}. "
     "An expiry close above it is staged in slices of this size. Empty = no slicing.",
     None, None),
    ("expiry", "expiry.cycle1_chase_tier", "string", "med",
     "Chase tier of expiry close cycle 1: low, med or high. Only 'high' "
     "prices through the touch.",
     None, None),
    ("expiry", "expiry.cycle2_chase_tier", "string", "high",
     "Chase tier of expiry close cycle 2: low, med or high.",
     None, None),
    ("expiry", "expiry.devolve_backfill_after_close_min", "float", 30.0,
     "Minutes after the MCX close at which the devolvement backfill runs.",
     _MIN, {"min": 1, "max": 240, "step": 1}),
    ("expiry", "expiry.urgent_alert_before_close_min", "float", 10.0,
     "Minutes before the market close at which the urgent 'close legs still "
     "open' alert is sent on an expiry day.",
     _MIN, {"min": 1, "max": 60, "step": 1}),
    ("expiry", "expiry.post_close_report_after_min", "float", 5.0,
     "Minutes after the market close at which the 'legs left open' report "
     "is sent on an expiry day.",
     _MIN, {"min": 0, "max": 120, "step": 1}),
    ("expiry", "expiry.post_close_report_window_min", "float", 60.0,
     "How long after its start the post-close report may still be sent "
     "(covers a restart or a missed check).",
     _MIN, {"min": 5, "max": 240, "step": 5}),
    ("expiry", "expiry.release_halt_check_before_close_min", "float", 75.0,
     "From this many minutes before the market close, alert when HALT is "
     "on while expiry closes are waiting held.",
     _MIN, {"min": 5, "max": 240, "step": 5}),
    ("expiry", "expiry.deadman_after_cycle_start_min", "float", 5.0,
     "Minutes after a close cycle's start at which the independent check "
     "alerts if the agent staged nothing for legs that still need closing.",
     _MIN, {"min": 1, "max": 30, "step": 1}),
    ("expiry", "expiry.readiness_check_after_open_min", "float", 5.0,
     "Minutes after the MCX open at which the expiry-day readiness check "
     "runs (agents active and live, HALT off, no simulator).",
     _MIN, {"min": 0, "max": 240, "step": 1}),
    ("expiry", "expiry.readiness_check_window_min", "float", 30.0,
     "How long after its start the readiness check may still run.",
     _MIN, {"min": 5, "max": 240, "step": 5}),
]

EXPIRY_SEEDS = [(row[0], row[1], row[2], row[3], RETIRED_NOTE + row[4], *row[5:])
                if row[1] in RETIRED_CYCLE_KEYS else row for row in EXPIRY_SEEDS]
