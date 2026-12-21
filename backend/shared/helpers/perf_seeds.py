"""Seeds for latency diagnostics and quote-gateway settings (2026-12-21)."""

PERF_SEEDS: list[tuple] = [
    ("performance", "perf.slow_call_ms", "int", 1000,
     "PERF diagnostics: a broker/quote call slower than this logs "
     "'PERF kind=SLOW-CALL' (grep PERF; GET /api/admin/perf/recent).",
     "ms", {"min": 100, "max": 60000, "step": 100}),
    ("performance", "perf.slow_route_ms", "int", 2000,
     "PERF diagnostics: a heavy route (positions, holdings, funds, orders, "
     "strategy-analytics, quote) slower than this logs 'PERF kind=SLOW-ROUTE'.",
     "ms", {"min": 200, "max": 120000, "step": 100}),
    ("performance", "perf.executor_queue_depth", "int", 4,
     "PERF diagnostics: quote-executor queue depth at/above this logs "
     "'PERF kind=EXECUTOR-BUSY'.", "calls", {"min": 1, "max": 200, "step": 1}),
    ("performance", "perf.window_minutes", "int", 15,
     "Window for the rolling per-route p50/p95/max on /api/admin/perf/recent.",
     "min", {"min": 1, "max": 240, "step": 1}),
    ("performance", "quote.cached_first_s", "float", 3.0,
     "A good broker quote younger than this is returned immediately and "
     "refreshed in the background (options spot/strategy/chain paths).",
     "s", {"min": 0, "max": 30, "step": 0.5}),
    ("performance", "quote.stale_max_s", "float", 30.0,
     "When a live quote call times out or fails, a good quote up to this "
     "old is served (logged PERF STALE-SERVED); older -> treated as failed.",
     "s", {"min": 0, "max": 300, "step": 1}),
]
