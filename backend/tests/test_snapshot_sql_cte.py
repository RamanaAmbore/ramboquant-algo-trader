from backend.tests.bg_source import bg_source
import inspect
import re

from backend.api.helpers.snapshot_sql import latest_batch_cte


def _n(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def test_holdings_form():
    assert _n(latest_batch_cte(kind_sql="= 'holdings'", cutoff_param="snapshot_cutoff")) == _n(
        "latest_batch AS ( SELECT account, MAX(captured_at) AS max_at FROM daily_book "
        "WHERE kind = 'holdings' AND ltp IS NOT NULL AND ltp > 0 "
        "AND captured_at < :snapshot_cutoff GROUP BY account )")


def test_overlay_form_has_no_cutoff():
    sql = _n(latest_batch_cte(kind_sql="= :kind"))
    assert "captured_at <" not in sql and "kind = :kind" in sql and "ltp > 0" in sql


def test_multikind_form_keeps_zero_ltp_funds_rows():
    sql = _n(latest_batch_cte(kind_sql="IN ('holdings', 'positions', 'funds')",
                              group_by_kind=True, require_ltp=False))
    assert "ltp" not in sql
    assert "SELECT account, kind, MAX(captured_at)" in sql and "GROUP BY account, kind" in sql


def test_readers_use_shared_builder_and_positions_difference_is_documented():
    import backend.api.background as bg
    import backend.api.helpers.snapshot_gate as sg
    import backend.api.routes.holdings as h
    import backend.api.routes.positions as p
    assert "latest_batch_cte" in inspect.getsource(sg.latest_snapshot_ltp_map)
    assert "latest_batch_cte" in inspect.getsource(h)
    assert "latest_batch_cte" in bg_source()
    assert "INTENTIONALLY not `snapshot_sql.latest_batch_cte`" in inspect.getsource(p)
