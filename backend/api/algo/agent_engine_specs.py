"""Built-in agent seed specs (loss / expiry / info / market-status / manual). Pure data, extracted from agent_engine.py."""

from backend.shared.helpers import market_times as _mt

BUILTIN_AGENTS = []


# ═══════════════════════════════════════════════════════════════════════════
#  Loss-rule agents (v2 grammar)
# ═══════════════════════════════════════════════════════════════════════════
#
# Each risk rule is an Agent row whose `conditions` is a grammar tree of
# metric/scope/op/value leaves combined by all/any/not. These replace the
# former alert_utils.check_and_alert hard-coded engine — the agent engine
# owns every loss/fund alert end-to-end.
#
# Notify channels + cooldown come from `_LOSS_AGENT_DEFAULTS`. The engine-
# wide suppression deltas and baseline-gate offset are read from
# backend_config.yaml (alert_suppress_delta_abs / _pct,
# alert_baseline_offset_min, alert_rate_window_min, alert_cooldown_minutes).

_LOSS_AGENTS = [
    # ── Consolidated loss-guardrails — one agent per (topic, scope) pair ──
    #
    # Each agent's condition tree uses `any:` to OR multiple threshold
    # types (static %, static ₹, rate ₹/min, rate %/min) together. The
    # alert dispatcher already renders one row per matched leaf, so a
    # single fire of e.g. loss-positions-total with three sub-conditions
    # crossed produces three detail rows in the Telegram message —
    # operator loses zero information vs 4 separate agents.
    #
    # Why per-account + total stay as SEPARATE agents per topic:
    #   - tier differs (acct = high, total = critical)
    #   - notify channels may differ (acct = telegram-only,
    #     total = telegram + email + pager)
    #   - actions may differ (acct = ping; total = future kill-switch)
    # Keep the seam so future config can diverge without re-splitting.
    #
    # See LAB_MCP_GUIDE.md section 7 for the consolidation rationale +
    # the retired slug list.

    # ── Positions: per-account guardrail (high tier) ────────────────────
    dict(slug="loss-positions-acct",
         long_name="when:positions.any_acct.pnl<=acct-thresholds   alert:high/tg+email+log   do:notify-only",
         tier="high",
         topic="positions_loss",
         name="Positions per-account loss guardrail",
         description=(
             "Fires when ANY account's positions trip the per-account "
             "static loss thresholds: -2% of margin OR -₹30k. "
             "Rate-of-change conditions have been moved to "
             "loss-rate-acct (critical tier, 10-min cooldown)."
         ),
         conditions={"any": [
             {"metric": "day_val", "scope": "positions.any_acct", "op": "<=", "value": -30000},
             {"metric": "day_pct", "scope": "positions.any_acct", "op": "<=", "value": -2.0},
         ]},
         scope="total",
         status="inactive",
         ),

    # ── Positions: per-account burn-rate guardrail (critical tier) ───────
    # Split from loss-positions-acct so rate conditions can have a shorter
    # cooldown (10 min vs 30 min) and critical-tier ntfy priority. A burn
    # rate that sustains beyond the first alert window needs to re-fire
    # quickly; static threshold alerts do not.
    dict(slug="loss-rate-acct",
         long_name="when:positions.any_acct.pnl_rate critical/tg+ntfy+log do:notify-only",
         tier="critical",
         topic="positions_loss",
         name="Positions per-account burn-rate guardrail",
         conditions={"all": [
             {"metric": "pnl_rate_abs", "scope": "positions.any_acct", "op": "<=", "value": -10000},
             {"metric": "pnl_rate_pct", "scope": "positions.any_acct", "op": "<=", "value": -0.25},
         ]},
         cooldown_minutes=10,
         status="inactive",
         ),

    # ── Positions: per-underlying burn-rate, gated on SIGNED theoretical-
    # vs-market loss divergence (critical tier) ─────────────────────────
    #
    # A plain rate-of-change alert (loss-rate-acct above) fires on ANY
    # fast burn, including a burn that's just the EXPECTED Greeks-implied
    # move for a big spot swing (e.g. a legit 3% NIFTY dump blowing
    # through a short-gamma book exactly as priced). Gating on the SIGNED
    # divergence first means this agent only fires when the underlying is
    # UNDERPERFORMING what the frozen-vol Greeks/IV-implied reprice (which
    # already prices in theta/time-value decay) would predict — i.e.
    # moving AWAY from the expected decay trajectory, not just making the
    # expected, already-priced-in move. See CLAUDE.md / grammar.py's
    # module comment above `_scope_positions_any_underlying` for the full
    # baseline-reprice design. Per-underlying (not per-account) because a
    # book-wide ₹ threshold means something different for a single-lot
    # collar than a 50-lot straddle.
    #
    # 2026-11-26 redesign (operator: "if the rate of change towards exp
    # max profit, that is okay. if it is away, that needs to be
    # alerted") — the ORIGINAL design (2026-10-22) used `abs(theoretical -
    # market)`, which fired on a pricing-anomaly divergence in EITHER
    # direction, including one where the book was doing BETTER than the
    # model predicted. A 6-perspective council review (research/risk/
    # architect/ux/devil's-advocate/perf) confirmed via `~/.claude/plans/
    # lovely-stirring-allen.md`: a literal "rate of change of raw
    # intrinsic-value-at-expiry" replacement (the operator's initial
    # framing, taken literally) would be structurally blind to theta/vega
    # bleed — a short-premium position sitting near flat spot reads ~0
    # rate while genuinely bleeding cash. The signed divergence AVOIDS
    # that blind spot for free: `theoretical` already accounts for
    # elapsed-time decay via the frozen-vol Black-Scholes/Black-76
    # reprice, so "underperforming theoretical" correctly catches a
    # position decaying WORSE than its own expected theta path, not just
    # a spot move. Metric flips from unsigned `underlying_loss_divergence`
    # to the new signed `underlying_loss_divergence_signed` (market minus
    # theoretical; negative = underperforming = adverse). Slug kept —
    # editing an existing builtin's spec in place preserves its alert
    # history (docs/reference/mcx-expiry.md precedent: prefer in-place edit over a fresh slug
    # whenever one row's history is worth keeping).
    #
    # Accepted tradeoff (confirmed with the architect reviewer): this
    # agent no longer catches a pricing anomaly that happens to make the
    # book look BETTER than the model predicts — rare and low-stakes next
    # to the adverse case, and `loss-positions-total`'s unrelated static
    # day_val/day_pct thresholds remain as an independent backstop for any
    # extreme absolute move either way. `loss-positions-total`'s own
    # pnl_rate_abs/pnl_rate_pct rate leaves are DELIBERATELY left
    # untouched by this redesign — the same council review found removing
    # them would regress the operator's own earlier, still-standing
    # instruction ("rate of change alert is the most important one...
    # resolve ambiguity toward STILL FIRING, not toward exclusion").
    #
    # Shipped INACTIVE at first (2026-10-22) pending a fix to the
    # reference-point mismatch between this agent's two gate sides — see
    # grammar_tokens/metric_underlying_market_loss.py's `_metric_underlying_market_loss` docstring. Fixed and
    # activated the same day; status now defaults to "active" via
    # `_LOSS_AGENT_DEFAULTS` like every other non-destructive loss agent.
    #
    # 2026-12 redesign — PORTFOLIO-WIDE, not per-underlying (operator:
    # raise the per-underlying -₹100k threshold to -₹5L and evaluate the
    # "total account" instead of per-underlying). Investigation confirmed
    # the agent was already cross-ACCOUNT (it sums every account's P&L
    # for a given underlying before comparing — the signed metric reused
    # here is unchanged); the only axis still splitting was per-
    # UNDERLYING. Confirmed via AskUserQuestion mid-investigation that
    # the intent is to flatten further, to one single portfolio-wide
    # number — mirroring `loss-positions-total`'s own leaf 1/leaf 2
    # pattern (`theoretical_total_loss` + its gated `theo_total_rate_
    # abs`/`theo_total_rate_pct` pair) exactly, applied here to the
    # SIGNED divergence instead of the raw theoretical value.
    #
    # Scope `positions.any_underlying` -> `positions.total` (reusing
    # `scope_positions_total.py` unchanged — the exact same TOTAL-row
    # scope `loss-positions-total` already uses). Metric `underlying_
    # loss_divergence_signed` -> `underlying_loss_divergence_total_
    # signed` (new resolver, Σ market−theoretical across every F&O
    # underlying, skip-not-zero-fill on an unavailable underlying — see
    # `grammar_tokens/metric_underlying_loss_divergence_total_signed.py`'s
    # own module docstring). Rate leaves `pnl_rate_abs`/`pnl_rate_pct`
    # (which tracked each underlying's own RAW MARKET P&L burn rate) ->
    # new `divergence_total_rate_abs`/`divergence_total_rate_pct` (which
    # track the rate of change of the NEW portfolio-wide DIVERGENCE total
    # itself — a genuinely different, and more faithful to this agent's
    # own "divergence" framing, rate signal than reusing the pre-existing
    # `positions.total`-scoped `pnl_rate_abs`/`pnl_rate_pct` tokens, which
    # already exist and would have measured raw market burn instead).
    # New module-level rate-history bucket, `grammar.PORTFOLIO_
    # DIVERGENCE_RATE_KEY`, written each tick by `agent_engine._update_
    # portfolio_divergence_total_history` — mirrors `_update_portfolio_
    # theo_total_history`'s own composition guard (leg-set changed, OR
    # an underlying's own availability flipped) so the rate window can
    # never silently misrepresent a changed book.
    #
    # The per-underlying SIGNED sibling metric (`underlying_loss_
    # divergence_signed`) and its own scope (`positions.any_underlying`)
    # are UNCHANGED and left in place — both remain catalog-registered
    # DSL tokens (`agent_grammar.yaml`) any custom/operator agent can
    # still author against; this redesign only changes what THIS
    # BUILTIN agent's own condition tree reads.
    #
    # `cooldown_minutes` 0 -> 30. The OLD `0` value (see the retired
    # per-underlying comment block immediately above) existed SOLELY to
    # stop one underlying's agent-level cooldown from silencing a
    # DIFFERENT underlying's breach — with a single portfolio-wide latch
    # there is only one key left to silence, so that rationale no longer
    # applies. 30 matches this file's own `_LOSS_AGENT_DEFAULTS` stock
    # value and `loss-positions-acct`'s cooldown — chosen over `loss-
    # positions-total`'s 45 because this agent's rate leaf is tuned
    # tighter (-₹10k/min vs -₹6k/min), i.e. it is meant to catch a
    # faster-moving signal, so a shorter re-alert window is the more
    # consistent choice.
    dict(slug="loss-positions-underlying-divergence",
         long_name="when:positions.total.divergence_signed<=-5L AND rate   alert:critical/tg+ntfy+log   do:notify-only",
         tier="critical",
         topic="positions_loss",
         name="Portfolio-wide adverse divergence + burn-rate guardrail",
         description=(
             "2026-12 redesign (operator: raise the per-underlying "
             "threshold to ₹5L and evaluate the 'total account' instead "
             "of per-underlying) — this agent is now a single PORTFOLIO-"
             "WIDE guard, not a per-underlying one. Fires when the Σ "
             "(market − theoretical) signed day-loss divergence across "
             "every F&O underlying currently held (skipping, never "
             "zero-filling, any underlying whose own divergence can't "
             "resolve this tick) UNDERPERFORMS its own Greeks/theta-"
             "model-predicted path by more than ₹500k (moving away from "
             "the expected decay trajectory, not just making the "
             "already-priced-in move) AND that same portfolio-wide total "
             "is also burning fast (-₹10k/min or -0.25%/min of total "
             "margin). Never fires when the portfolio total is "
             "OUTPERFORMING the model, however large that gap — "
             "unchanged from the original 2026-11-26 signed, adverse-"
             "only design; only the SCOPE (per-underlying -> portfolio-"
             "total) and the threshold (-₹100k -> -₹500k) changed here. "
             "The rate leaves now track the rate of change of this "
             "agent's OWN portfolio-wide divergence total (divergence_"
             "total_rate_abs/pct), not raw market P&L burn — see "
             "CLAUDE.md's dated entry for the full rationale, including "
             "why the old agent-level cooldown=0 workaround (needed only "
             "to stop one underlying's cooldown from silencing a "
             "different underlying's breach) is no longer needed with a "
             "single portfolio-wide latch."
         ),
         conditions={"all": [
             {"metric": "underlying_loss_divergence_total_signed", "scope": "positions.total",
              "op": "<=", "value": -500000},
             {"any": [
                 {"metric": "divergence_total_rate_abs", "scope": "positions.total", "op": "<=", "value": -10000},
                 {"metric": "divergence_total_rate_pct", "scope": "positions.total", "op": "<=", "value": -0.25},
             ]},
         ]},
         cooldown_minutes=30,
         ),

    # ── Positions: total guardrail (critical tier) ──────────────────────
    #
    # 2026-11 noise-reduction redesign (operator complaint: too many
    # serious alerts; 6-agent council review before shipping — see
    # CLAUDE.md's "Market daily window"-adjacent risk-council precedent
    # for this review convention). Two independent changes to the old
    # flat `any[day_val<=-50000, day_pct<=-2.0, pnl_rate_abs<=-6000,
    # pnl_rate_pct<=-0.25]` tree:
    #
    #   (B) day_val floor raised -50,000 -> -100,000. A 14-day replay of
    #       real fires found 8 of the 15 day_val-only fires sat between
    #       -50,550 and -88,700 with day_pct under -0.6% — small,
    #       marginal, the actual source of most reported noise. None of
    #       them also crossed a rate threshold (those still fire via the
    #       rate leaf regardless of this floor). -100,000 sits well below
    #       2026-10-30's own first fire (-177,300), so that incident
    #       still fires, and still fires early.
    #
    #   (C) The rate leaves (pnl_rate_abs / pnl_rate_pct) are no longer
    #       bare — they're gated behind "the day is either already
    #       negative, OR it has dropped >= ₹20,000 from its own session
    #       peak in the last 30 minutes" (`max_drawdown_pnl(30)`, the
    #       registered call-syntax metric wrapping
    #       `Context.window_drawdown` — see grammar_tokens/
    #       metric_max_drawdown_pnl.py; NOT `window_drawdown` directly,
    #       which is a Context method, not a DSL token). A bare
    #       `day_val < 0` gate (the operator's original ask) was found by
    #       the risk council to have a permanent, session-long blind
    #       spot: an account at +₹600k that bleeds -₹10k/min for 30
    #       minutes but ends the day at +₹300k never crosses day_val<0,
    #       so the rate leaves would never fire for that whole session no
    #       matter how severe the bleed. The drawdown-from-peak leaf
    #       closes that gap.
    #
    #       Threshold choice, deliberately LOOSE, not tight (2026-11,
    #       mid-task operator correction, relayed explicitly: "rate of
    #       change alert is the most important one" — do not let this
    #       redesign narrow rate-of-change coverage relative to the old
    #       bare condition; any ambiguity resolves toward STILL FIRING,
    #       not toward exclusion). -₹20,000 is intentionally small —
    #       roughly 3-5 minutes' worth of the -₹6,000/min rate floor
    #       itself — so the gate only filters a genuinely negligible,
    #       near-zero-magnitude rate reading (a computational edge case
    #       `windowed_rate`'s own ≥3-sample / ≥80%-span robustness guard
    #       is meant to prevent, but isn't airtight against). Any REAL,
    #       sustained rate breach — which by construction already implies
    #       a multi-minute decline on that same order of magnitude or
    #       larger — passes this gate in virtually every real scenario.
    #       This is a conscious reversal of this redesign's OWN earlier,
    #       tighter -₹100,000 draft threshold (sized to match the day_val
    #       floor for symmetry) once the operator's priority ordering was
    #       made explicit mid-implementation: noise-reduction on this one
    #       leaf is subordinate to never missing a genuine fast decline.
    #       See `test_loss_positions_total_drawdown_gate.py` for the
    #       giveback acceptance case and the near-zero-artifact exclusion
    #       case. Nesting shape (`all[...]` wrapping `any[...]`) has a
    #       live precedent in this exact file —
    #       `loss-positions-underlying-divergence` a few entries above.
    #
    #   (D) cooldown 30 -> 45 minutes. Per the risk council: most of the
    #       "17 fires in one day" symptom was independent per-leaf
    #       latches (day_val and pnl_rate_abs each escalating on their
    #       own key) co-firing, not purely the cooldown window being too
    #       short — (B) and the rich-alert consolidation (component A,
    #       `_ae_group_alert_rows`) already reduce a meaningful share of
    #       that without touching timing. Kept modest since this agent is
    #       meant to catch an 11.5-hour sustained grind.
    #
    # See `_ae_is_stale_loss_positions_total_cond` below for the one-time
    # migration that force-syncs an already-seeded row still at the
    # ANCIENT (pre-drawdown-gate) shape, and `_AE_CONTENT_MATCHED_COND_
    # MIGRATIONS["loss-positions-total"]` for the 2026-11-28 migration
    # that force-syncs a row still at the drawdown-gated market-P&L
    # shape this redesign retires — a code-only change here is otherwise
    # inert against a live DB row (`_ae_sync_existing_builtin` never
    # force-syncs conditions/cooldown except via these narrow,
    # content-matched detectors).
    dict(slug="loss-positions-total",
         long_name="when:positions.total.theoretical<=total-thresholds   alert:critical/tg+email+log   do:notify-only",
         tier="critical",
         topic="positions_loss",
         name="Positions total loss guardrail",
         description=(
             "2026-11-28 redesign (operator: 'look for theoretical loss "
             "for alert' instead of market loss) — this agent is now PURE "
             "F&O THEORETICAL LOSS, with NO equity leaf at all. Deliberate "
             "scope tradeoff, not an oversight: a pure equity-position "
             "loss no longer fires this guard. Three independent leaves, "
             "any[]-combined: (1) theoretical_total_loss<=-200000 — the "
             "book's lifetime-since-ENTRY theoretical shortfall (a LEVEL: "
             "Σ qty×(model_price_now−avg_cost) across every F&O leg, "
             "frozen-vol Black-Scholes/Black-76 reprice at live spot/time, "
             "same primitives the per-underlying divergence gate uses — "
             "NOT a theta/vega-blind raw intrinsic-value metric). (2) a "
             "rate-of-change pair (theo_total_rate_abs<=-6000 or "
             "theo_total_rate_pct<=-0.25) on leaf 1's OWN value, gated on "
             "leaf 1 having ALREADY crossed its own threshold — directly "
             "implements 'only... when the total theoretical loss crosses "
             "the threshold'. (3) theoretical_daily_loss<=-100000 — "
             "TODAY's theoretical P&L move (a DELTA since the per-session "
             "frozen baseline, summed per-underlying). Replaces the old "
             "market-P&L day_val/day_pct static floors and the drawdown-"
             "from-peak-gated rate leaves outright — that mechanism does "
             "not carry over. See CLAUDE.md's dated entry for the full "
             "rationale, including the known vega limitation (a frozen "
             "σ cannot see intraday IV expansion — a pure IV-spike loss "
             "on a short-premium book, with no theta/spot move, fires "
             "nothing here)."
         ),
         # 2026-11-29 audit finding, reviewed and confirmed NOT a bug — the
         # 9d4dadc6c floor bump (-100000 -> -200000) silently doubled two
         # downstream numbers derived from this leaf's own |threshold|:
         # the in-session re-fire (escalation) step in
         # `_v2_leaf_should_fire` (`step = abs(thr)`, so a second fire now
         # needs the value to move a further -200000, not -100000 — the
         # last-fired value plus another |thr|, not a fixed -400000) and
         # the hysteresis recovery band in `_v2_recovered_past_band`
         # (`rearm_at = thr - worse_dir * 0.2 * abs(thr)`, now ~-160000
         # instead of ~-80000 before the value recovers enough to clear
         # the latch). Neither function takes an independently-settable
         # step/band — every ordered-op leaf on EVERY agent in
         # `_LOSS_AGENTS` (loss-positions-acct, loss-rate-acct, etc.) and
         # every other agent in the codebase derives both from the SAME
         # leaf's own raw threshold; `test_agent_latch.py`'s escalation
         # tests exercise this generically (agent_slug="agent", not
         # scoped to this agent). This is the system-wide, intentional
         # design — coupling escalation/recovery magnitude to a leaf's
         # own threshold is how the whole re-alert mechanism works, not
         # something this floor bump introduced. Any future change to
         # this leaf's threshold moves its own re-fire distance and
         # recovery band in lockstep, by design — see
         # `TestLossPositionsTotalEscalationStepScalesWithThreshold`
         # in test_loss_agents.py, which pins the exact -400000 re-fire
         # distance and -160000 recovery point for the CURRENT -200000
         # floor so a future silent floor change can't drift these
         # numbers without the test catching it.
         conditions={"any": [
             {"metric": "theoretical_total_loss", "scope": "positions.total",
              "op": "<=", "value": -200000},
             {"all": [
                 {"metric": "theoretical_total_loss", "scope": "positions.total",
                  "op": "<=", "value": -200000},
                 {"any": [
                     {"metric": "theo_total_rate_abs", "scope": "positions.total",
                      "op": "<=", "value": -6000},
                     {"metric": "theo_total_rate_pct", "scope": "positions.total",
                      "op": "<=", "value": -0.25},
                 ]},
             ]},
             {"metric": "theoretical_daily_loss", "scope": "positions.total",
              "op": "<=", "value": -100000},
         ]},
         scope="total",
         cooldown_minutes=45,
         ),

    # ── Funds: margin shortfall warning (early-warning before negative) ──
    dict(slug="loss-margin-low",
         long_name="when:funds.any_acct.avail_margin>0&&<25000   alert:high/tg+email+ntfy+log   do:notify-only",
         tier="high",
         topic="funds_warning",
         name="Margin shortfall warning",
         description=(
             "Fires when any ONE account's avail_margin falls strictly "
             "between ₹0 and ₹25,000 — an early-warning buffer alert, below "
             "the critical loss-funds-negative threshold (margin < 0). "
             "Shipped inactive from 2026-09 due to two now-fixed defects: "
             "(1) `all[]` used to flatten cross-account matches, so one "
             "account's leaf-1 match could combine with a DIFFERENT "
             "account's leaf-2 match and fire with no single account "
             "satisfying both leaves — fixed by `_eval_all`'s per-account "
             "join (agent_evaluator.py, 'Fix #2'). (2) Dhan/Groww funds "
             "adapters defaulted a genuinely-unmapped field to a coerced "
             "0.0, indistinguishable from a real zero balance, which "
             "combined with (1) to produce 61 false fires in 60 days — "
             "fixed via `_dhan_num_or_none`/`_gf_or_none` (None, not 0.0, "
             "on a missing field) and `_metric_avail_margin`'s `_num_or_none` "
             "(missing-vs-zero convention, 'Fix #3'). Both fixes are "
             "tested (test_agent_evaluator.py::TestAllJoinsSameAccount, "
             "test_funds_missing_vs_zero.py) and confirmed live on prod's "
             "conn_service. Reactivated 2026-11-28 after confirming no "
             "account currently falls in the false band. Known residual, "
             "not yet observed live, flagged for monitoring: Groww's "
             "avail_margin reads `clear_cash` only (excludes "
             "`collateral_available`), so a collateral-funded Groww "
             "account with low free cash but ample collateral-backed "
             "margin could still read misleadingly low here — a semantic "
             "gap, not a missing-vs-zero bug, and a separate follow-up if "
             "it ever materializes."
         ),
         conditions={"all": [
             {"op": "<", "scope": "funds.any_acct", "metric": "avail_margin", "value": 25000},
             {"op": ">", "scope": "funds.any_acct", "metric": "avail_margin", "value": 0},
         ]},
         scope="total",
         ),

    # ── Funds: operational negatives (one agent — both are critical) ────
    dict(slug="loss-funds-negative",
         long_name="when:funds.any_acct.cash<0 OR margin<0   alert:critical/tg+email+log   do:notify-only",
         tier="critical",
         topic="funds_warning",
         name="Account funds gone negative (cash or margin)",
         description=(
             "Fires when ANY account's cash OR available margin dips "
             "below zero. Both critical, both about operational health — "
             "consolidated into one agent."
         ),
         conditions={"any": [
             {"metric": "cash",         "scope": "funds.any_acct", "op": "<", "value": 0},
             {"metric": "avail_margin", "scope": "funds.any_acct", "op": "<", "value": 0},
         ]},
         scope="total",
         ),

    # ── Auto-close on severe loss (destructive — ships INACTIVE) ────────
    # Kept as its own agent (not consolidated) because:
    #   - it carries a destructive ACTION (chase_close_positions), not
    #     just notify — needs independent on/off control
    #   - operators frequently want this off while keeping the
    #     loss-positions-total alert on
    #   - auto-close has its own audit story (broker-touching) — easier
    #     to read in /admin/research → Audit when isolated
    dict(slug="loss-pos-total-auto-close",
         long_name="when:positions.total.pnl<=-50k   alert:critical/tg+email+log   do:chase-close(total)",
         tier="critical",
         topic="positions_loss",
         name="Auto-close positions on total ≥ ₹50k loss",
         description=(
             "When total positions pnl ≤ -₹50k, calls chase_close_positions "
             "(adaptive limit-order chase engine) to flatten every open "
             "position. Ships INACTIVE — destructive; enable from /agents "
             "after you've run the simulator against it."
         ),
         conditions={"metric": "pnl", "scope": "positions.total", "op": "<=", "value": -50000},
         scope="total",
         actions=[
             {"type": "chase_close_positions",
              "params": {"scope": "total", "timeout_minutes": 10, "adjust_pct": 0.1}},
         ],
         status="inactive",
         ),
]


# Enrich each row with the common notify + cooldown shape so BUILTIN_AGENTS
# keeps its existing keys; the engine's scheduler reads these fields.
# email + ntfy removed from defaults — routing now driven by alert_routing in
# backend_config.yaml. ntfy priority is set per-agent (high or urgent) below.
_LOSS_AGENT_DEFAULTS = dict(
    events=[
        {"channel": "telegram", "enabled": True},
        {"channel": "log",      "enabled": True},
    ],
    actions=[],                 # notify-only. Attach actions via admin UI later.
    schedule="market_hours",
    cooldown_minutes=30,
    status="active",            # v2 grammar is now the sole loss-alert engine
)

# ntfy priority per agent slug. critical-tier agents → urgent; high-tier → high.
_LOSS_AGENT_NTFY: dict[str, str] = {
    "loss-positions-acct":                   "high",
    "loss-rate-acct":                        "urgent",
    "loss-positions-underlying-divergence":  "urgent",
    "loss-positions-total":                  "urgent",
    "loss-margin-low":                       "high",
    "loss-funds-negative":                   "urgent",
    "loss-pos-total-auto-close":             "urgent",
}

for _a in _LOSS_AGENTS:
    for _k, _v in _LOSS_AGENT_DEFAULTS.items():
        _a.setdefault(_k, _v)
    _a.update(order_class="loss_stop", run_priority=2)   # #224: ahead of profit booking
    _slug = _a.get("slug", "")
    if _slug in _LOSS_AGENT_NTFY and not any(
        e.get("channel") == "ntfy" for e in _a.get("events", [])
    ):
        _a["events"] = list(_a["events"]) + [
            {"channel": "ntfy", "enabled": True, "priority": _LOSS_AGENT_NTFY[_slug]},
        ]
BUILTIN_AGENTS.extend(_LOSS_AGENTS)


# ── Expiry-day agents (Item 1 / Phase 25) ────────────────────────────
#
# One seeded agent (the legacy `expiry-day-equity-itm-auto-close`/
# `expiry-day-commodity-itm-auto-close` pair that used to live here was
# retired 2026-10-29 — superseded by the single, consolidated
# `expiry-day-itm-auto-close` in `_EXPIRY_DAY_AWARENESS_AGENTS` below,
# which covers both exchanges in one agent per operator instruction. See
# that block's own comment for the full history).
_EXPIRY_AGENTS = [
    dict(slug="expiry-day-positions-alert",
         long_name="when:positions.expiring_today.days<=1.5   alert:high/tg+email+log   do:notify-only",
         tier="high",
         topic="expiry_warning",
         name="Positions expiring today — review alert",
         description=(
             "Notify-only. Fires once per session when ANY open F&O "
             "position is expiring today (days_until_expiry ≤ 1.5). "
             "Lets the operator review + manually close before the "
             "existing ExpiryEngine bg task takes over at scheduled "
             "times. Ships INACTIVE — enable once you've reviewed "
             "what 'positions expiring today' surfaces on a real "
             "expiry day."
         ),
         conditions={"metric": "days_until_expiry",
                     "scope": "positions.expiring_today",
                     "op": "<=", "value": 1.5},
         scope="total",
         schedule="market_hours",
         cooldown_minutes=180,        # one alert per half-day, max
         status="inactive",
         ),
]
_EXPIRY_AGENT_DEFAULTS = dict(
    events=[
        {"channel": "telegram", "enabled": True},
        {"channel": "email",    "enabled": True},
        {"channel": "log",      "enabled": True},
        {"channel": "ntfy",     "enabled": True},
    ],
    actions=[],
)
for _a in _EXPIRY_AGENTS:
    for _k, _v in _EXPIRY_AGENT_DEFAULTS.items():
        _a.setdefault(_k, _v)
BUILTIN_AGENTS.extend(_EXPIRY_AGENTS)


# ── Expiry risk alert agents ──────────────────────────────────────────
#
# Two active (not INACTIVE) notify-only agents that fire during market
# hours on expiry day whenever any position requires active management:
#   - NFO: ITM options (risk of assignment/STT trap) or open futures
#     (must be rolled or closed before expiry)
#   - MCX: any open position (broker auto-settles at a potentially
#     unfavourable price if not manually closed)

_EXPIRY_RISK_AGENT_DEFAULTS = dict(
    schedule="market_hours",
    # Raised 60→240 (2026-11-26, operator: "too many alerts on the
    # previous day of expiry of mcx. need to reduce it.") — the base
    # scope `positions.expiring_today` deliberately looks ahead up to
    # 1.5 days (see that module's own docstring for why; NOT narrowed
    # here, since narrowing it would reduce the early-warning behaviour
    # several other callers share), so a still-unhedged leg can match
    # on every poll throughout market_hours on the day BEFORE its own
    # expiry. At the old 60-min cooldown that's up to ~8-14 re-fires
    # across a full previous-day trading session for ONE leg (latch key
    # is per account+tradingsymbol — see `_latch_key`). 240 min (4h)
    # cuts that to ~2-4 re-fires/day while still giving several
    # reminders before `expiry-day-preclose-alert`/`expiry-day-itm-
    # auto-close` take over in the final 60/65-minute window on the
    # actual expiry day (those two use their own short 30-min cooldown
    # for a different, deliberate reason — see their own comment block
    # below).
    cooldown_minutes=240,
    actions=[],
    status="active",
    tier="high",
    topic="expiry_warning",
    events=[
        {"channel": "telegram", "enabled": True},
        {"channel": "email",    "enabled": True},
        {"channel": "log",      "enabled": True},
        {"channel": "ntfy",     "enabled": True, "priority": "high"},
    ],
)

# 2026-11 same-window consolidation (operator finding: 3 alerts could
# fire within ~1 minute of each other on an expiry day, 30 min before
# close — this generic reminder, the expiry risk alert, and the
# richer `expiry-day-preclose-alert` with the actual position
# breakdown). Each risk alert's own `all[]` now ADDS a suppression leaf
# — `not{all[is_{exch}_expiry_today==1, minutes_until_{exch}_close<=65]}`
# (retimed 30→65 on 2026-11-22, alongside `expiry-day-preclose-alert`'s
# own retime) — so it goes quiet specifically during its OWN exchange's
# 65-minute pre-close window on an expiry day (the exact window
# `expiry-day-preclose-alert` already reports the same position in,
# with strictly more content), while continuing to fire normally the
# rest of market hours and on any non-expiry day. Content-matched
# one-time migrations for both agents' pre-consolidation condition
# shapes live in `_ae_sync_existing_builtin` (see
# `_AE_CONTENT_MATCHED_COND_MIGRATIONS` below) — a bare edit here does
# NOT reach an already-seeded prod/dev row on its own.
#
# 2026-11-19 — `expiry-mcx-risk-alert` was merged into `expiry-nfo-
# risk-alert` (edited in place). REVERSED 2026-11-26 — live operator
# report: "i don't have any nfo positions. i got nfo expiration alerts
# with mcx positions." Confirmed via a direct read of `agent_events`
# on prod: every real fire of the merged agent for several hours
# matched ONLY `positions.expiring_today.mcx_unhedged` (real MCX GOLD
# legs, zero NFO), yet the alert's own stored `name` field — itself
# stale, since `name` is one of the fields `_ae_sync_existing_builtin`
# never force-syncs, so the 2026-11-19 merge's own "NFO or MCX..."
# rename never reached the already-seeded prod/dev row — still read
# "NFO expiry risk...", with no mention of MCX at all. An operator with
# zero NFO exposure has no way to read that as "this is actually about
# MCX." The fix is NOT just a name sync: the merge itself conflated two
# genuinely different alerts under one slug the moment either exchange
# alone matches, which is the common case (confirmed live: MCX fires
# routinely while NFO has had zero matches). Split back into two
# exchange-pure agents, each named and scoped unambiguously:
# `expiry-nfo-risk-alert` (NFO-only) and `expiry-mcx-risk-alert`
# (re-created; confirmed via a direct DB read that zero rows with this
# slug survive on either prod or dev, so this is a fresh insert, not a
# migration). Each keeps its own exchange-scoped pre-close suppression
# leaf unchanged from the merged shape (`nse_*` for NFO, `mcx_*` for
# MCX) — hoisting a single shared leaf would still let one exchange's
# pre-close window suppress the other's breach, the same reasoning the
# 2026-11-19 merge already documented for why the two `all[]` branches
# never shared one outer suppression term.
#
# Distinct topics (`expiry_warning_nfo` / `expiry_warning_mcx`), NOT
# the shared `expiry_warning` topic the generic-reminder/preclose/
# morning-preview family uses. This was flagged during planning and
# confirmed by reading `_compute_topic_suppression()`: when two agents
# share one topic and both buffer a fire in the SAME run_cycle tick,
# one is suppressed and its matches are MERGED into the winner's alert
# body — which would silently reproduce the exact bug being fixed here
# (an MCX match folded into whichever agent's alert wins the tie-break
# that tick, possibly the NFO-named one) the first time both genuinely
# co-fire. A distinct topic per exchange makes that structurally
# impossible for this pair, while leaving the existing, intentional
# same-topic dedup among the generic-reminder/preclose/auto-close/
# morning-preview agents (which all still share `expiry_warning`)
# completely unchanged.
#
# Content-matched one-time migration for the pre-split merged
# condition shape lives in `_AE_CONTENT_MATCHED_COND_MIGRATIONS`
# (`agent_engine.py`) — confirmed byte-for-byte identical on both prod
# and dev via a direct DB read before writing the migration key, so one
# key correctly matches both. `name`/`long_name`/`description`/`topic`
# are separately force-synced by `_ae_sync_expiry_risk_alert_split()`
# (also value-gated against the exact pre-split stock values) — a bare
# `conditions` migration alone would leave the stale "NFO or MCX..."
# name in place, reproducing the same confusion this split exists to fix.
_EXPIRY_RISK_AGENTS = [
    {
        "slug": "expiry-nfo-risk-alert",
        "name": "NFO expiry risk — ITM options or open futures",
        "long_name": "when:positions.expiring_today.nfo.pnl>=-inf AND NOT(nse_preclose_window)   alert:high/tg+email+ntfy(high)+log   do:notify-only",
        "description": "Fires on expiry day when any NFO position is ITM (option) or is an open future — both require active management before the exchange settles the contract. Suppressed during NSE's own pre-close alert window (expiry.preclose_alert_before_close_min, default 75 minutes before the close), where expiry-day-nse-preclose-alert already reports the same thing (split exchange-pure from expiry-day-preclose-alert, 2026-11-26). Exchange-pure: never fires on an MCX-only match — see `expiry-mcx-risk-alert` for that (split 2026-11-26, was briefly merged into this one row 2026-11-19 to 2026-11-26).",
        "topic": "expiry_warning_nfo",
        "conditions": {"all": [
            # 2026-11-24 fix (audit finding #14): the NFO leaf used to
            # be `any[is_itm==1, is_future==1]`, evaluated by the
            # GENERIC is_itm metric per row — which silently drops a
            # row with an unresolvable spot price (no match, no log),
            # unlike the MCX branch below. The scope itself
            # (`positions.expiring_today.nfo`) now owns that
            # membership test AND fails loud on an unresolved spot
            # (see that module's own docstring) — this leaf is now a
            # tautological sentinel, mirroring the MCX agent's own
            # `pnl >= -999999999` pattern: the scope's own
            # classification fully decides membership.
            {"op": ">=", "scope": "positions.expiring_today.nfo", "metric": "pnl", "value": -999999999},
            # Follows the pre-close alert window setting (default T-75): the
            # same token the pre-close alert agent fires on, never a literal.
            {"not": {"op": "==", "scope": "funds.total",
                     "metric": "is_nse_expiry_preclose_alert_window", "value": 1.0}},
        ]},
    },
    {
        "slug": "expiry-mcx-risk-alert",
        "name": "MCX expiry risk — unhedged options",
        "long_name": "when:positions.expiring_today.mcx_unhedged.pnl>=-inf AND NOT(mcx_preclose_window)   alert:high/tg+email+ntfy(high)+log   do:notify-only",
        "description": "Fires on expiry day when any MCX option position is unhedged after the real engine's 4-rule netting (or UNKNOWN-moneyness) — this additionally risks an unfavourable broker auto-settlement. A lone expiring MCX future with no option leg is never itself flagged (futures are netting partners only, never a needs_close candidate in their own right). Suppressed during MCX's own pre-close alert window (expiry.preclose_alert_before_close_min, default 75 minutes before the close), where expiry-day-mcx-preclose-alert already reports the same thing (split exchange-pure from expiry-day-preclose-alert, 2026-11-26). Exchange-pure: never fires on an NFO-only match — see `expiry-nfo-risk-alert` for that (split 2026-11-26, was briefly merged into that one row 2026-11-19 to 2026-11-26).",
        "topic": "expiry_warning_mcx",
        "conditions": {"all": [
            {"op": ">=", "scope": "positions.expiring_today.mcx_unhedged", "metric": "pnl", "value": -999999999},
            # Follows the pre-close alert window setting (default T-75): the
            # same token the pre-close alert agent fires on, never a literal.
            {"not": {"op": "==", "scope": "funds.total",
                     "metric": "is_mcx_expiry_preclose_alert_window", "value": 1.0}},
        ]},
    },
]

for _a in _EXPIRY_RISK_AGENTS:
    for _k, _v in _EXPIRY_RISK_AGENT_DEFAULTS.items():
        _a.setdefault(_k, _v)

BUILTIN_AGENTS.extend(_EXPIRY_RISK_AGENTS)


# ── Expiry-day agents (2026-10-28, retimed 2026-10-29, consolidated
# 2026-10-29, split exchange-pure 2026-11-26) ─────────────────────────
#
# History: `expiry-day-mcx`/`expiry-day-nse` (bare `is_{mcx,nse}_
# expiry_today==1` leaf) fired at the first tick of the expiry day,
# hours before close. Retimed same day to `expiry-day-mcx-v2`/
# `expiry-day-nse-v2` (compound `all[]`, 30-min-before-close window) —
# retired a few hours later by a 2026-10-29 consolidation into ONE alert
# + ONE order-placer spanning both exchanges, per three direct operator
# instructions that same session: (1) "can you create one agent for
# order placing and one agent for alert instead of two", (2) "why can't
# you have one agent for nfo and mcx" / "let the function that you
# register identify the positions, 30 mins before market close, etc." —
# move the exchange-loop and lead-time check OUT of the DSL condition
# tree and INTO the registered Python function, and (3) "alert agent 30
# mins before expiry market closure, close agents 25 mins before".
#
# SPLIT BACK exchange-pure, 2026-11-26 — live incident: the combined
# `expiry-day-preclose-alert` fired with a self-contradicting body ("a
# position expires today, within 65 minutes of that exchange's close" +
# "No MCX F&O positions are expiring today — nothing to close"), because
# its shared condition carried no exchange identity AND the underlying
# gate used a ≤1.5-day lookahead (fixed too — see
# `metric_is_expiry_preclose_alert_window.py`'s module docstring). Same
# failure class, same fix shape, as the `expiry-nfo-risk-alert`/
# `expiry-mcx-risk-alert` split earlier that same day (see
# `_EXPIRY_RISK_AGENTS` above). The 2026-10-29 consolidation's OWN
# stated reasons (fewer agents, Python-side exchange loop instead of a
# DSL compound tree) are preserved: the exchange-loop/lead-time logic
# still lives in Python (`_expiry_preclose_exchanges()`), just bound
# twice via a per-exchange factory — mirroring `metric_is_expiry_
# morning_preview_window.py`'s own precedent — rather than duplicated.
# Only the DSL-visible shape changes: 2 combined agents become 4
# exchange-pure ones.
#
# RETIRE + RESHIP, not an in-place edit (same reasoning as every prior
# round in this file): a condition-SHAPE change (combined flat leaf →
# per-exchange flat leaf) is exactly the case `_ae_should_reset_
# conditions()` does not recognize, so an in-place edit would leave an
# already-seeded row stuck on its OLD combined condition forever. New
# slugs let `_ae_prune_retired_builtins` delete the 2 stale rows
# (`expiry-day-preclose-alert`, `expiry-day-itm-auto-close`) and
# `seed_agents` insert these 4 fresh. Accepted tradeoff, same as the
# risk-alert split: the old rows' alert history/trigger_count is lost,
# not carried over — a HELD order an old agent already staged is
# unaffected (`AlgoOrder.agent_id` is a plain stored value, never a live
# FK with cascade-on-delete; release/auto-release reads it directly).
#
# Each new agent reads ONE flat, per-exchange leaf condition —
# `is_{mcx,nse}_expiry_preclose_{alert,close}_window`
# (grammar_tokens/metric_is_expiry_preclose_{alert,close}_window.py,
# `_metric_factory_is_expiry_preclose_window_for_exchange`). schedule=
# "always" + no fire_at_time, since these tokens are already
# clock-derived. Each agent gets its OWN `topic`
# (`expiry_warning_{mcx,nse}_{preclose,close}`) — distinct from
# `expiry_warning_mcx`/`expiry_warning_nfo` (the risk-alert pair) and
# the shared `expiry_warning` the morning-preview/generic-reminder
# agents still use — a shared topic merges same-tick co-fires' match
# data into one winner's alert body (see `_compute_topic_suppression`),
# which would reproduce the exact cross-exchange conflation this split
# exists to fix the first time two of these four agents genuinely
# co-fire in one cycle.
#
# Cooldown is 30 min per agent (unchanged from the combined shape's own
# 2026-11-22 retime), NOT the 22h used elsewhere in this file — now also
# genuinely exchange-scoped (each agent's own metric/latch never
# overlaps the sibling exchange's), on top of the periodic-re-scan
# reasoning that justified 30 min in the first place: at 65/60-minute
# windows, a single scan at T-60 has no periodic re-scan of its own
# before close, so a leg that turns genuinely unnetted-ITM in that last
# hour (price moves against it after the T-60 scan) would go unflagged
# until next-day review without each agent's OWN periodic re-fire
# covering the gap. 30 min lets each itm-auto-close agent re-fire ~2
# times inside its own 60-min window (T-60, T-30), re-running
# `ExpiryEngine.scan_positions()` each time. A re-fire is safe for an
# already-HELD leg (the per-leg dedup guard inside `record_held_order()`,
# order_hold_gate.py, returns the existing HELD row's id instead of
# duplicating it) AND for a leg the operator already released and is
# still chasing (`position_busy()`, expiry.py, skips
# any leg with an unresolved order — HELD, OPEN, or CANCEL_FAILED —
# already open this session). So a re-fire only ever stages a genuinely
# NEW unnetted-ITM leg. Each preclose-alert agent gets the same 30-min
# cooldown so the operator is re-notified of a newly-staged leg too,
# not left to notice only from the Held Orders card.
#
# The real timing+identification work (what ExpiryEngine finds) lives
# in the registered functions, not the condition:
# `_v2_expiry_preclose_alert_section(context, exchange)` (render, called
# from `_v2_send_rich_alert`'s reminder-only branch, one call per
# exchange) for the alert pair; `_action_live_expiry_auto_close`
# (actions_live.py, unchanged — already supported narrowing to one
# exchange via `params.exchange`, which each itm-auto-close agent below
# now sets) for the order-placer pair.
_EXPIRY_DAY_AWARENESS_AGENTS = [
    {
        "slug": "expiry-day-mcx-preclose-alert",
        "name": "MCX expiry pre-close",
        "long_name": "when:is_mcx_expiry_preclose_alert_window==1   schedule:always/cooldown:45   alert:high/tg+email+ntfy(high)+log   do:notify-only",
        "description": (
            "Fires 75 minutes before MCX's own close (cycle 1 alert) and "
            "again 45 minutes later, at T-30 (cycle 2 alert), when "
            "a held MCX F&O position expires exactly today. Lists the "
            "affected underlying roots and which positions are genuinely "
            "unnetted after the real 4-rule netting pass and need closing "
            "— via ExpiryEngine.scan_positions(), the same read-only "
            "identification the order-placing sibling agent uses. "
            "Exchange-pure: never fires on an NFO-only match — see "
            "expiry-day-nse-preclose-alert for that (split 2026-11-26, "
            "was briefly a single combined expiry-day-preclose-alert "
            "2026-10-29 to 2026-11-26)."
        ),
        "schedule": "always",
        # 45 = alert lead (75) minus the cycle 2 alert (T-30): exactly two
        # alerts, T-75 and T-30; the next would fall after the close.
        "cooldown_minutes": 45,
        "tier": "high",
        "topic": "expiry_warning_mcx_preclose",
        "status": "active",
        "actions": [],
        "conditions": {"op": "==", "scope": "funds.total",
                        "metric": "is_mcx_expiry_preclose_alert_window", "value": 1.0},
        "events": [
            {"channel": "telegram", "enabled": True},
            {"channel": "email",    "enabled": True},
            {"channel": "log",      "enabled": True},
            {"channel": "ntfy",     "enabled": True, "priority": "high"},
        ],
    },
    {
        "slug": "expiry-day-nse-preclose-alert",
        "name": "NSE expiry pre-close",
        "long_name": "when:is_nse_expiry_preclose_alert_window==1   schedule:always/cooldown:45   alert:high/tg+email+ntfy(high)+log   do:notify-only",
        "description": (
            "Fires 75 minutes before NSE's own close (cycle 1 alert) and "
            "again 45 minutes later, at T-30 (cycle 2 alert), when "
            "a held NSE/NFO F&O position expires exactly today. Lists "
            "the affected underlying roots and which positions are "
            "ITM/NTM (no netting exception) and need closing — via "
            "ExpiryEngine.scan_positions(), the same read-only "
            "identification the order-placing sibling agent uses. "
            "Exchange-pure: never fires on an MCX-only match — see "
            "expiry-day-mcx-preclose-alert for that (split 2026-11-26, "
            "was briefly a single combined expiry-day-preclose-alert "
            "2026-10-29 to 2026-11-26)."
        ),
        "schedule": "always",
        # 45 = alert lead (75) minus the cycle 2 alert (T-30): exactly two
        # alerts, T-75 and T-30; the next would fall after the close.
        "cooldown_minutes": 45,
        "tier": "high",
        "topic": "expiry_warning_nse_preclose",
        "status": "active",
        "actions": [],
        "conditions": {"op": "==", "scope": "funds.total",
                        "metric": "is_nse_expiry_preclose_alert_window", "value": 1.0},
        "events": [
            {"channel": "telegram", "enabled": True},
            {"channel": "email",    "enabled": True},
            {"channel": "log",      "enabled": True},
            {"channel": "ntfy",     "enabled": True, "priority": "high"},
        ],
    },
    {
        "slug": "expiry-day-mcx-itm-auto-close",
        "order_class": "expiry_close", "run_priority": 1,
        "name": "MCX expiry unnetted auto-close",
        "long_name": "when:is_mcx_expiry_preclose_close_window==1   schedule:always/cooldown:15   alert:critical/tg+email+ntfy(high)+log   do:expiry-auto-close",
        "description": (
            "Fires starting 70 minutes before MCX's own close (5 min "
            "after the sibling alert's 75-min window), then re-scans and "
            "re-fires every 15 minutes while still in that window (lowered "
            "from 30, R2 audit fix 2026-11-29 — a leg whose first HIGH-"
            "tier chase attempt fails otherwise got essentially no "
            "further automatic retry until too close to the real close) "
            "— closing the gap where a leg could turn unnetted-ITM in the "
            "last hour and go unflagged. Chase-closes MCX's unnetted "
            "ITM/NTM residual (per the real 4-rule netting pass) via "
            "ExpiryEngine.scan_positions()+close_positions(). Each "
            "re-fire only ever acts on a genuinely NEW unnetted-ITM leg — "
            "close_positions() skips any leg that already has an "
            "unresolved order this session (HELD, OPEN from an operator "
            "release still chasing, or CANCEL_FAILED), never just an "
            "already-HELD one. Every close is HELD by default "
            "(HoldCategory.EXPIRY_CLOSE, "
            "hold.expiry_close_released=False) — this agent stages orders "
            "for review, it does not place live trades unless the "
            "operator explicitly releases that category from "
            "/admin/settings. Exchange-pure: never closes an NFO-only "
            "match — see expiry-day-nse-itm-auto-close for that (split "
            "2026-11-26, was briefly a single combined "
            "expiry-day-itm-auto-close 2026-10-29 to 2026-11-26)."
        ),
        "schedule": "always",
        "cooldown_minutes": 15,
        "tier": "critical",
        "topic": "expiry_warning_mcx_close",
        "status": "active",
        # trade_mode (2026-10-31 fix, live-incident, preserved across the
        # split): never set here before, so this agent silently inherited
        # execution.default_agent_trade_mode ('paper') — every real close
        # on its first live trading day ran through PaperTradeEngine
        # instead of the real hold-gate path (HoldCategory.EXPIRY_CLOSE,
        # see the docstring above), so the staged-for-review HELD order
        # this agent's whole design depends on never actually got
        # created. The real safety net stays intact regardless of this
        # field — a close still only reaches the broker if the operator
        # explicitly releases hold.expiry_close_released.
        "trade_mode": "live",
        # params.exchange narrows `_action_live_expiry_auto_close` to
        # MCX only — that action already intersects this with its own
        # re-derived in-window exchange set before closing anything
        # (actions_live.py, unchanged by this split; see its own
        # docstring for the 2026-11-24 fix that added this param).
        "actions": [
            {"type": "expiry_auto_close", "params": {"exchange": "MCX"}},
        ],
        "conditions": {"op": "==", "scope": "funds.total",
                        "metric": "is_mcx_expiry_preclose_close_window", "value": 1.0},
        # ntfy(high) added 2026-11-22 (operator: real-money milestone,
        # orders staged HELD and waiting for release need an urgent
        # mobile push, matching the sibling alert agent's own channel
        # set) — additive-sync in `_ae_sync_existing_builtin` pushes
        # this to an already-seeded prod/dev row on next restart with
        # no migration needed; it never removes an operator-added
        # channel.
        "events": [
            {"channel": "telegram", "enabled": True},
            {"channel": "email",    "enabled": True},
            {"channel": "log",      "enabled": True},
            {"channel": "ntfy",     "enabled": True, "priority": "high"},
        ],
    },
    {
        "slug": "expiry-day-nse-itm-auto-close",
        "order_class": "expiry_close", "run_priority": 1,
        "name": "NSE expiry ITM auto-close",
        "long_name": "when:is_nse_expiry_preclose_close_window==1   schedule:always/cooldown:15   alert:critical/tg+email+ntfy(high)+log   do:expiry-auto-close",
        "description": (
            "Fires starting 70 minutes before NSE's own close (5 min "
            "after the sibling alert's 75-min window), then re-scans and "
            "re-fires every 15 minutes while still in that window (lowered "
            "from 30, R2 audit fix 2026-11-29 — a leg whose first HIGH-"
            "tier chase attempt fails otherwise got essentially no "
            "further automatic retry until too close to the real close) "
            "— closing the gap where a leg could turn ITM in the last hour "
            "and go unflagged. Chase-closes every NFO ITM/NTM leg (no "
            "netting exception) via ExpiryEngine.scan_positions()+"
            "close_positions(). Each re-fire only ever acts on a "
            "genuinely NEW ITM leg — close_positions() skips any leg "
            "that already has an unresolved order this session (HELD, "
            "OPEN from an operator release still chasing, or "
            "CANCEL_FAILED), never just an already-HELD one. Every close "
            "is HELD by default (HoldCategory.EXPIRY_CLOSE, "
            "hold.expiry_close_released=False) — this agent stages orders "
            "for review, it does not place live trades unless the "
            "operator explicitly releases that category from "
            "/admin/settings. Exchange-pure: never closes an MCX-only "
            "match — see expiry-day-mcx-itm-auto-close for that (split "
            "2026-11-26, was briefly a single combined "
            "expiry-day-itm-auto-close 2026-10-29 to 2026-11-26)."
        ),
        "schedule": "always",
        "cooldown_minutes": 15,
        "tier": "critical",
        "topic": "expiry_warning_nse_close",
        "status": "active",
        "trade_mode": "live",
        "actions": [
            {"type": "expiry_auto_close", "params": {"exchange": "NFO"}},
        ],
        "conditions": {"op": "==", "scope": "funds.total",
                        "metric": "is_nse_expiry_preclose_close_window", "value": 1.0},
        "events": [
            {"channel": "telegram", "enabled": True},
            {"channel": "email",    "enabled": True},
            {"channel": "log",      "enabled": True},
            {"channel": "ntfy",     "enabled": True, "priority": "high"},
        ],
    },
    # Morning preview — TWO separate agents, one per exchange, added
    # 2026-11-22 (operator: "the morning mcx or nfo message, instead of
    # just showing it is market close day, it should show the positions
    # that need to be closed at that time"). Deliberately NOT one shared
    # agent like the pre-close pair above — see
    # `metric_is_expiry_morning_preview_window.py`'s own module
    # docstring for why a shared metric/agent is unsafe here (MCX opens
    # 09:00, NSE 09:15 — only ~15 min apart, and `_cycle_in_cooldown`
    # gates at the AGENT level, so one agent firing for MCX would block
    # it from ever evaluating NSE's own branch on a dual-expiry day).
    # Each token is produced by `_metric_factory_is_expiry_morning_
    # preview_window(exchange, open_buffer_minutes)` — the SAME factory
    # bound twice, not two hand-duplicated copies — so "the time should
    # be a parameter in the function... to make it generic" applies
    # here too, same as the pre-close pair's own factory.
    # cooldown_minutes=1320 (22h, "once per day") is SAFE here because
    # each agent's own metric/latch is exchange-specific — unlike the
    # pre-close pair's shared metric, there is no cross-exchange
    # collision risk to design around, matching the exact precedent
    # `market-preclose-mcx-v2`/`market-preclose-nonmcx` already use
    # (two separate agents, each cooldown=1320) for the identical reason.
    #
    # R7 audit fix (2026-11-29) — these two agents shared the bare
    # `topic="expiry_warning"` (now `expiry_warning_mcx_morning`/
    # `expiry_warning_nse_morning`), the exact shared-topic merge risk
    # `expiry-nfo-risk-alert`/`expiry-mcx-risk-alert`'s own split (see
    # that block's own comment above, "Distinct topics...") was designed
    # to avoid: `_compute_topic_suppression()` only collides two agents
    # that BOTH buffer a fire in the SAME run_cycle tick. In normal
    # operation that never happens here — MCX's window opens ~09:05,
    # NSE's ~09:20, 15 minutes apart. The real risk is a RESTART race: a
    # process down across both windows comes back up with BOTH
    # conditions already true on its first tick, buffering both fires in
    # the one tick — one would be suppressed and its unhedged-roots list
    # silently merged into the OTHER exchange's alert body, the same
    # mislabeling-risk class the NFO/MCX risk-alert split fixed for a
    # different pair.
    #
    # Investigated before this fix (per the audit instruction to check
    # for a reopened dedup/double-alert interaction first): grepped every
    # `topic="expiry_warning"` / `"topic": "expiry_warning"` literal in
    # this file. Three readers/writers found: this pair, plus the
    # legacy `expiry-day-positions-alert` (`_EXPIRY_AGENTS`, "Ships
    # INACTIVE" — status is force-synced back to inactive on every
    # restart via `_ae_guard_seed_status`, so it never actually
    # participates in a live `run_cycle` tick today). `expiry-nfo-risk-
    # alert`/`expiry-mcx-risk-alert` already moved OFF the shared topic
    # in their own 2026-11-26 split (`expiry_warning_nfo`/`_mcx`); the
    # `topic="expiry_warning"` at `_EXPIRY_RISK_AGENT_DEFAULTS` is dead
    # for topic purposes — both entries in `_EXPIRY_RISK_AGENTS` set
    # their own `"topic"` key explicitly, so `setdefault()` never applies
    # it. Conclusion: moving this pair off `expiry_warning` removes a
    # live-but-narrow restart-race risk and does NOT reopen any
    # EXISTING, intentional same-topic dedup — no other currently-active
    # agent shares this topic with either of these two.
    {
        "slug": "expiry-day-mcx-morning-preview",
        "name": "MCX morning preview",
        "long_name": "when:is_mcx_expiry_morning_preview_window==1   schedule:always/cooldown:1320   alert:high/tg+email+ntfy(high)+log   do:notify-only",
        "description": (
            "Fires once in the morning on an MCX expiry day, once MCX's "
            "own session has been open at least 5 minutes (so a real LTP "
            "tick has landed). Lists the affected underlying roots and "
            "which positions are tentatively unnetted after the real "
            "4-rule netting pass, priced at today's opening LTP — via "
            "ExpiryEngine.scan_positions(), the same read-only "
            "identification the pre-close/close-action siblings use. "
            "Explicitly framed as tentative: final staging for review "
            "happens later, 1 hour before MCX's own close."
        ),
        "schedule": "always",
        "cooldown_minutes": 1320,
        "tier": "high",
        "topic": "expiry_warning_mcx_morning",
        "status": "active",
        "actions": [],
        "conditions": {"op": "==", "scope": "funds.total",
                        "metric": "is_mcx_expiry_morning_preview_window", "value": 1.0},
        "events": [
            {"channel": "telegram", "enabled": True},
            {"channel": "email",    "enabled": True},
            {"channel": "log",      "enabled": True},
            {"channel": "ntfy",     "enabled": True, "priority": "high"},
        ],
    },
    {
        "slug": "expiry-day-nse-morning-preview",
        "name": "NSE morning preview",
        "long_name": "when:is_nse_expiry_morning_preview_window==1   schedule:always/cooldown:1320   alert:high/tg+email+ntfy(high)+log   do:notify-only",
        "description": (
            "Fires once in the morning on an NSE/NFO expiry day, once "
            "NSE's own session has been open at least 5 minutes (so a "
            "real LTP tick has landed). Lists the affected underlying "
            "roots and which NFO positions are ITM/NTM (no netting "
            "exception), priced at today's opening LTP — via "
            "ExpiryEngine.scan_positions(), the same read-only "
            "identification the pre-close/close-action siblings use. "
            "Explicitly framed as tentative: final staging for review "
            "happens later, 1 hour before NSE's own close."
        ),
        "schedule": "always",
        "cooldown_minutes": 1320,
        "tier": "high",
        "topic": "expiry_warning_nse_morning",
        "status": "active",
        "actions": [],
        "conditions": {"op": "==", "scope": "funds.total",
                        "metric": "is_nse_expiry_morning_preview_window", "value": 1.0},
        "events": [
            {"channel": "telegram", "enabled": True},
            {"channel": "email",    "enabled": True},
            {"channel": "log",      "enabled": True},
            {"channel": "ntfy",     "enabled": True, "priority": "high"},
        ],
    },
]

BUILTIN_AGENTS.extend(_EXPIRY_DAY_AWARENESS_AGENTS)
from backend.api.algo.expiry_close_agent_spec import EXPIRY_CLOSE_CYCLES_AGENT  # noqa: E402  #127
BUILTIN_AGENTS.append(EXPIRY_CLOSE_CYCLES_AGENT)  # replaces the four agents above (kept, set inactive)


# ── Exit-rule agent: auto-close a short option at 75% of premium
#    captured (Sprint 4 / final sprint of the auto-close-short-option
#    plan) ────────────────────────────────────────────────────────────
#
# Builds on three prior sprints, none of which are modified here:
#   Sprint 1 — `positions.any_symbol` fan-out scope, `gain_from_entry_
#     pct` metric, `_latch_key`'s symbol dimension (`5583e869`).
#   Sprint 2 — a per-(account,exchange,symbol) close lock inside
#     `chase_order()` itself (`4aea966a`).
#   Sprint 3 — the generic hold/require_release/release_timeout_minutes
#     infra: `HoldCategory.AGENT_CLOSE`, the hold check inside
#     `_dispatch_live_action`, operator-cancel suppression, the
#     auto-release background scan, and `short_option_gain_from_entry_
#     pct` (`e7563522`, `6c426e1a`, `d17a93be`, `bd0d2a9f`, `2421034e`).
#
# `short_option_gain_from_entry_pct` folds the qty<0 direction check and
# the CE/PE instrument-type check INSIDE itself, so this agent's whole
# condition is a SINGLE leaf — `agent_evaluator._eval_all`'s confirmed
# cross-join bug (Sprint 1's Spike A) over a fan-out scope only matters
# for an `all[]` of separate leaves, which this agent deliberately never
# uses.
#
# `cooldown_minutes: 0` is load-bearing, not an oversight (confirmed via
# a real read of `_cycle_in_cooldown`/`_ae_cycle_eval_and_buffer`): a
# persistent agent's status moves to `'cooldown'` after EVERY fire
# (`_cycle_compute_post_fire_status`), and `_ae_cycle_eval_and_buffer`
# returns BEFORE buffering any new fire while `_cycle_in_cooldown(agent)`
# is true — that gate is AGENT-LEVEL, not per-leaf, so a non-zero
# `cooldown_minutes` here would silently block a SECOND, DIFFERENT short
# leg from ever being evaluated while the agent is still cooling down
# from the FIRST leg's fire. `_cycle_in_cooldown` computes `elapsed <
# agent.cooldown_minutes`, which is always False once the stored value
# is `0`, so the agent-level gate never blocks. Per-leg dedup still
# applies: `_v2_apply_escalation_gate` falls back to `cfg['cooldown_min']`
# (the `alerts.cooldown_minutes` setting, default 30) whenever `agent.
# cooldown_minutes` is falsy (`0 or cfg[...]`), so the SAME leg does not
# re-fire on every single poll tick — it is gated by that per-leaf
# cooldown, by the Sprint-1 symbol-keyed latch's own escalation rule
# (re-fires only after moving another full |threshold| worse, which a
# percentage metric capped near 100 can realistically never do), and —
# independently — by the hold-staging path's own dedup (`_al_find_held_
# agent_close`: an existing HELD row is never re-alerted) and cancel-
# suppression (`_al_agent_close_recently_cancelled_this_session`).
#
# `trade_mode: "live"` is set EXPLICITLY — the exact field the
# 2026-10-31 `expiry-day-itm-auto-close` incident (see that agent's own
# comment above) was caused by omitting. Without it, this agent would
# silently inherit `execution.default_agent_trade_mode` ("paper"), and
# `_dispatch_live_action`'s `require_release` hold check — the ENTIRE
# point of this agent — is only ever reached on the live branch
# (`_resolve_mode`'s mode resolution, consulted one level up by `_al_
# dispatch_by_mode`); a paper-mode close never reaches it at all. Dev
# (non-main branch) still forces paper regardless of this field — see
# "Execution Modes" in docs/reference/execution-modes.md's branch-gate note — so the hold path
# only ever engages on a prod/main deploy.
#
# `require_release: True` routes every `close_position` of this agent
# through `_al_maybe_stage_agent_close_hold` instead of the broker
# handler. #223: the action's `autorelease` (off) and `hold_min` (15)
# decide whether the HELD close is ever released by itself.
#
# `tier: "medium"` is this agent's OWN alert tier (ntfy priority for its
# rich alert) — a genuine profit-taking opportunity, not a risk event,
# so it does not get the 3x urgent ntfy repeat `tier="critical"` agents
# get. This is independent of the SEPARATE `action_required=True` the
# hold-staging alert (`_al_send_agent_close_hold_alert`, Sprint 3,
# UNMODIFIED here) always sets on ITS OWN alert — that one forces urgent
# ntfy + a forced email regardless of this agent's tier, because it
# carries the concrete held-order id an operator needs to act on. One
# real fire therefore produces TWO alerts: this agent's own medium-tier
# rich alert (enriched below with the conditional deadline/cancel text
# and sibling-leg context), and the hold's own urgent action-required
# alert. Both are accepted, by design — see `_v2_exit_tp_short_option_
# enrichment`'s own docstring for why THIS alert's deadline text must
# stay conditional ("if staged...") rather than asserting a concrete
# time: this agent's own alert fires unconditionally on every breach,
# before it can know whether the hold-staging path actually staged
# anything (it can be suppressed by an earlier cancel this session, an
# already-HELD row, or a failed position verification).
#
# `$row`-bound close_position params ({"account": "account_id"},
# {"symbol": "symbol"}, {"exchange": "exchange"}) mirror Sprint 1's own
# `_CLOSE_ACTION` fixture verbatim (`test_sprint1_autoclose_foundation.
# py`) — no `qty`/`side` override, so `_al_close_resolve_position`
# derives the full offsetting close from the real live position, the
# same verified-close machinery `_action_live_close_position` itself
# uses.
_EXIT_TP_SHORT_OPTION_ACTIONS = [{
    "type": "close_position",
    "params": {
        "account":  {"$row": "account_id"},
        "symbol":   {"$row": "symbol"},
        "exchange": {"$row": "exchange"},
        # #223: the operator may switch auto release on.
        "autorelease": False,
        "hold_min": 15,
    },
}]

_EXIT_TP_SHORT_OPTION_AGENT = {
    "slug": "exit-tp-short-option", "order_class": "profit_booking", "run_priority": 8,
    "name": "Auto-close short option at 75% profit",
    "long_name": (
        "when:positions.any_symbol.short_option_gain_from_entry_pct>=75   "
        "schedule:market_hours/cooldown:0   alert:medium/tg+email+ntfy+log   "
        "do:close_position(autorelease=false, hold_min=15)"
    ),
    "description": (
        "Per-leg: when a SHORT option position has captured 75% of its "
        "premium (short_option_gain_from_entry_pct >= 75; long legs, "
        "non-options and legs expiring today never match), stages a HELD "
        "close for the operator instead of placing it. You have 15 minutes "
        "to act. Auto release is OFF: the close stays held until released "
        "or cancelled, and is cleared at session end. Set autorelease=true "
        "on the close_position action to release it after hold_min minutes; "
        "the profit target and the broker order book are checked again "
        "first. Side, quantity and product are verified against the live "
        "position at release time."
    ),
    # `kind` is omitted — the Agent model's own column default ("cycle")
    # applies, same convention as every other BUILTIN_AGENTS entry in
    # this file (`_ae_build_agent_row` does not read a `kind` key at
    # all; none of this file's other spec dicts set one either).
    "schedule": "market_hours",
    "cooldown_minutes": 0,
    "tier": "medium",
    "topic": "profit_exit",
    "status": "active",
    "trade_mode": "live",
    "require_release": True,
    "conditions": {
        "op": ">=",
        "scope": "positions.any_symbol",
        "metric": "short_option_gain_from_entry_pct",
        "value": 75,
    },
    "actions": _EXIT_TP_SHORT_OPTION_ACTIONS,
    "events": [
        {"channel": "telegram", "enabled": True},
        {"channel": "email",    "enabled": True},
        {"channel": "log",      "enabled": True},
        {"channel": "ntfy",     "enabled": True, "priority": "default"},
    ],
}
BUILTIN_AGENTS.append(_EXIT_TP_SHORT_OPTION_AGENT)


# ── Market open/close info agents ────────────────────────────────────
#
# Notify-only agents that fire at exact market open/close times.
# schedule="always" because these must fire at off-peak hours too
# (market open is outside market_hours gate at 09:15 IST). The
# cooldown_minutes=1320 (22 hours) ensures at most one fire per day.
# Condition is a perpetually-true avail_margin >= -999999999 so the
# evaluator always returns a match when the fire_at_time window is open.

_INFO_AGENT_DEFAULTS = dict(
    schedule="always",
    cooldown_minutes=1320,
    actions=[],
    status="active",
    tier="info",
    topic="market_status",
    events=[
        {"channel": "telegram", "enabled": True},
        {"channel": "log",      "enabled": True},
        {"channel": "ntfy",     "enabled": True, "priority": "default"},
    ],
)

from backend.shared.helpers import market_times as _mt  # noqa: E402

_INFO_AGENTS = [
    {
        "slug": "market-open-nse",
        "name": "NSE market open",
        "long_name": "when:fire_at=09:15   alert:info/tg+ntfy(default)+log   do:notify-only",
        "description": "Fires once at NSE open (09:15 IST) on NSE trading days only (not on an NSE holiday while MCX trades).",
        "fire_at_time": _mt.NSE_OPEN_STR,
        "conditions": {"op": ">=", "scope": "funds.any_acct", "metric": "avail_margin", "value": -999999999},
    },
    {
        # GAP-34 (#25): the MCX counterpart; fires on MCX trading days including an
        # NSE holiday (see agent_fire_at.py). Brand-new slug, no migration hazard.
        "slug": "market-open-mcx",
        "name": "MCX market open",
        "long_name": "when:fire_at=09:00   alert:info/tg+ntfy(default)+log   do:notify-only",
        "description": "Fires once at MCX open (09:00 IST, 17:00 on an MCX holiday with an evening session) on MCX trading days, including NSE holidays.",
        "fire_at_time": _mt.hhmm(_mt.MCX_OPEN),
        "conditions": {"op": ">=", "scope": "funds.any_acct", "metric": "avail_margin", "value": -999999999},
    },
    {
        # 2026-10-28: `market-preclose-mcx` (fire_at_time="23:00" sentinel
        # condition) is RETIRED in favour of this slug. Do not reuse the
        # old slug for a changed trigger mechanism — `_ae_sync_existing_
        # builtin` only conditionally re-syncs `conditions` (via
        # `_ae_should_reset_conditions`, which doesn't recognize this
        # sentinel-to-token migration) while unconditionally re-syncing
        # `fire_at_time`, so an in-place edit would have left an
        # already-seeded prod/dev row with fire_at_time=None synced but
        # the OLD always-true condition un-synced — firing at market-
        # open instead of 30 min before MCX close. A brand-new slug lets
        # `_ae_prune_retired_builtins` delete the stale row cleanly and
        # `seed_agents` insert this one fresh. See CLAUDE.md's
        # "Market-cycle event tokens" section for the token data flow.
        "slug": "market-preclose-mcx-v2",
        "name": "MCX pre-close",
        "long_name": "when:minutes_until_mcx_close<=30   schedule:always/cooldown:1320   alert:info/tg+ntfy(default)+log   do:notify-only",
        "description": "Fires once 30 minutes before MCX's own session closes today.",
        "conditions": {"op": "<=", "scope": "funds.total", "metric": "minutes_until_mcx_close", "value": 30},
        # 2026-10-28 operator instruction: MCX pre-close is an important
        # event and must reach every channel, not just the shared
        # market-open-nse default (telegram+ntfy+log). Own explicit
        # `events` override (not the shared _INFO_AGENT_DEFAULTS dict
        # below, which only fills keys via setdefault) so market-open-nse
        # is deliberately left untouched — operator named MCX pre-close
        # only.
        #
        # 2026-12-03 CORRECTION (operator: "market open and close alerts
        # should not reach email") — this `events` list (and every other
        # cycle agent's) is COSMETIC/display-only on the /agents page; it
        # has never actually controlled real delivery. Every cycle agent
        # in BUILTIN_AGENTS renders through the SAME generic multiplexer,
        # `RICH_ALERT_AGENT`/`agent-alert-rich` (see `event_agents.py:
        # _render_rich_alert`), whose own fixed channel set — resolved
        # from `alert_routing._PER_SLUG_OVERRIDES["agent-alert-rich"]`,
        # never from THIS dict — is what every cycle agent actually sent
        # through, regardless of what its own `events` said (confirmed
        # via a live prod `log_events` delivery trace: `market-open-nse`,
        # whose own `events` below carries no email entry at all, still
        # sent one). The 2026-10-28 instruction above is honoured now via
        # a dedicated opt-OUT row in `alert_routing._PER_SLUG_OVERRIDES
        # ["market-preclose-mcx-v2"]`, consulted by `_render_rich_alert`
        # — NOT by editing this field, which stays as it was (still
        # claiming `email`, left alone on purpose so a future reader
        # comparing this comment to the field isn't misled into "fixing"
        # a drift that was already deliberate). `long_name` above (which
        # DOES force-sync to an already-seeded row — see `_ae_sync_
        # existing_builtin`) has been corrected to drop "+email".
        "events": [
            {"channel": "telegram", "enabled": True},
            {"channel": "log",      "enabled": True},
            {"channel": "ntfy",     "enabled": True, "priority": "default"},
            {"channel": "email",    "enabled": True},
        ],
    },
    {
        # Brand-new slug, no migration hazard — the non-MCX (NSE/equity)
        # counterpart to market-preclose-mcx-v2 above. Uses the shared
        # _INFO_AGENT_DEFAULTS channel set (telegram+ntfy(default)+log)
        # via setdefault below — email was not named for this one.
        #
        # 2026-11 same-window consolidation (operator finding): on an
        # NSE expiry day, this generic reminder used to fire in the
        # SAME ~1-minute window as `expiry-day-preclose-alert`, which
        # already covers the same "30 min before NSE close" moment with
        # strictly more useful content (the real position breakdown).
        # Added `is_nse_expiry_today==0` so this reminder only fires on
        # a NON-expiry day. `market-preclose-mcx-v2` is deliberately
        # left untouched — `expiry-day-preclose-alert` covers BOTH
        # exchanges in one alert, so only the NSE-side generic reminder
        # needs this suppression. Content-matched one-time migration for
        # this condition shape lives in `_ae_sync_existing_builtin` (see
        # `_AE_CONTENT_MATCHED_COND_MIGRATIONS` below) — a bare edit
        # here does NOT reach an already-seeded prod/dev row on its own.
        "slug": "market-preclose-nonmcx",
        "name": "NSE pre-close",
        "long_name": "when:minutes_until_nse_close<=30 AND NOT(nse_expiry_today)   schedule:always/cooldown:1320   alert:info/tg+ntfy(default)+log   do:notify-only",
        "description": "Fires once 30 minutes before NSE's own session closes today, on a non-expiry day. On an NSE expiry day, expiry-day-nse-preclose-alert already covers this same moment with the real position breakdown.",
        "conditions": {"all": [
            {"op": "<=", "scope": "funds.total", "metric": "minutes_until_nse_close", "value": 30},
            {"op": "==", "scope": "funds.total", "metric": "is_nse_expiry_today",     "value": 0.0},
        ]},
    },
]

for _a in _INFO_AGENTS:
    for _k, _v in _INFO_AGENT_DEFAULTS.items():
        _a.setdefault(_k, _v)

BUILTIN_AGENTS.extend(_INFO_AGENTS)


# ── Market status report agent (Item 3, 2026-10-22) ─────────────────
#
# Reports NSE/MCX open-or-closed status, hours when open, closure reason
# when closed, at 05:35 IST daily. `_task_performance`'s loop (the only
# caller of `run_cycle()`) does `if not open_segments: continue` — it
# skips agent evaluation entirely whenever no `_get_segments()` segment
# is open per THAT function's own gate, which uses the broad
# exchange_schedule hours (08:00 open), NOT each segment's real
# 09:00/09:15 session start. `market-open-nse` (fire_at_time=09:15)
# fires because 09:15 is already PAST that 08:00 gate — not because
# that time literally coincides with NSE's own session boundary.
# (`market-preclose-mcx-v2`/`market-preclose-nonmcx` no longer use a
# fire_at_time at all — they trigger off the `minutes_until_{mcx,nse}_
# close` token instead, see the "Expiry-day awareness agents" /
# `_INFO_AGENTS` block above.) 05:35 IST is still BEFORE that
# 08:00 gate on every day, open or closed, so it is unconditionally true
# at 05:35 regardless of market state. No `fire_at_time` choice inside
# the normal agent-engine trigger mechanism can satisfy "fires whether
# the market is open or closed" (a fully closed day never calls
# `run_cycle` at all — the 08:00 gate never opens that day either). So
# this agent's real
# trigger is a dedicated background tick,
# `background.py:_ds_tick_market_status_report` (runs from
# the market cycle's `market_status_report` task, which is NOT
# gated on any segment being open) — NOT `run_cycle`/BUILTIN_AGENTS
# evaluation. This row exists purely so the report shows up on the
# /agents page and the operator can pause it via the ordinary active/
# inactive status toggle (`background._market_status_agent_is_active`
# reads this row's `status` column before firing). `schedule="never"`
# makes that explicit — `run_cycle` always skips a `schedule="never"`
# agent (see `_cycle_should_skip_schedule`), so `conditions`/
# `fire_at_time` below are informational metadata only, not a real
# trigger. The actual telegram-vs-ntfy routing (ntfy only when at least
# one segment is open today) is content-conditional — something the
# generic `events` channel fan-out can't express — so delivery is
# entirely inside the `send_market_status` action handler
# (`actions_live._action_live_send_market_status`), called directly by
# the background tick. `events` here deliberately lists ONLY the `log`
# channel; it is never actually consulted by the real trigger path, and
# including telegram/ntfy here would be actively misleading (they are
# NOT what fires).
_MARKET_STATUS_AGENTS = [
    {
        "slug": "market-status-report",
        "name": "Daily market status report",
        "long_name": "when:fire_at=05:35(bg-tick, not run_cycle)   alert:info/log   do:send_market_status",
        "description": (
            "Fires at 05:35 IST daily via a dedicated background tick (not "
            "run_cycle — no fire_at_time inside the agent engine can run "
            "before any segment opens) — reports NSE/MCX open-or-closed "
            "status, hours when open, closure reason when closed. Telegram "
            "always (open or closed); ntfy only when at least one segment "
            "is open today. Pause/resume via this row's status toggle."
        ),
        "fire_at_time": _mt.hhmm(_mt.market_status_report_start()),
        "schedule": "never",
        "conditions": {"op": ">=", "scope": "funds.any_acct", "metric": "avail_margin", "value": -999999999},
        "actions": [{"type": "send_market_status"}],
        "events": [{"channel": "log", "enabled": True}],
    },
]

for _a in _MARKET_STATUS_AGENTS:
    for _k, _v in _INFO_AGENT_DEFAULTS.items():
        _a.setdefault(_k, _v)

BUILTIN_AGENTS.extend(_MARKET_STATUS_AGENTS)


# ── Manual agent: every operator-initiated order submit fires under
#    this slug so the audit trail (/agents Events tab + agent_events
#    table) shows manual + automated fires in one consistent stream.
#    No condition (null = doesn't run in run_cycle), no cooldown
#    (operator clicks are not throttled).
MANUAL_AGENT = dict(
    slug="manual",
    long_name="when:manual(operator-order)   alert:log-only   do:audit-trail",
    name="Manual operator order",
    description="Every order placed manually via ticket / chain / command writes an event here. No automated triggering.",
    conditions=None,
    events=[
        {"channel": "telegram", "enabled": True},
        {"channel": "email",    "enabled": True},
        {"channel": "log",      "enabled": True},
        {"channel": "ntfy",     "enabled": True},
    ],
    actions=[],
    scope="manual",
    schedule="never",          # never picked up by run_cycle
    cooldown_minutes=0,
    status="active",
)
BUILTIN_AGENTS.append(MANUAL_AGENT)
