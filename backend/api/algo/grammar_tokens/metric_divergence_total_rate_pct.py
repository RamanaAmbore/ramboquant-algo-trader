"""Metric resolver — `divergence_total_rate_pct`: rate of change of the
portfolio-wide `underlying_loss_divergence_total_signed` value,
expressed as a %/min of the TOTAL account margin base (leaf 2 of the
2026-12 `loss-positions-underlying-divergence` total-portfolio redesign
— mirrors `metric_theo_total_rate_pct.py`'s own shape exactly, applied
to the divergence-total bucket instead of the theoretical-total
bucket)."""

from __future__ import annotations

from backend.api.algo.grammar import PORTFOLIO_DIVERGENCE_RATE_KEY


def _metric_divergence_total_rate_pct(ctx, row):
    return ctx.rate_pct(PORTFOLIO_DIVERGENCE_RATE_KEY)
