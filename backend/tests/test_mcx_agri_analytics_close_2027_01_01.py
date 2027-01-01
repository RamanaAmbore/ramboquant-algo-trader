"""Payoff pricing of MCX agri contracts ends at the agri close (issue 209).

The screen counts days-to-expiry to 17:00 for agri roots; the analytics curve
used the non-agri evening close, so on expiry day it kept hours of time value.
"""
import inspect
import re
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo.derivatives import days_to_expiry, mcx_non_agri_close_time
from backend.api.helpers import fo_contract as fo
from backend.api.routes import options

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 18)
FRONTEND_ROOTS = Path(__file__).resolve().parents[2] / "frontend/src/lib/data/underlyingRoots.js"


@pytest.mark.parametrize("root", ["COTTON", "MENTHAOIL", "CPO", "KAPAS", "cardamom"])
def test_agri_close_is_17_00(root):
    assert fo.mcx_analytics_close_hm(root, DAY) == (17, 0)


def test_non_agri_keeps_the_dst_close():
    ct = mcx_non_agri_close_time(DAY)
    assert fo.mcx_analytics_close_hm("CRUDEOIL", DAY) == (ct.hour, ct.minute)
    assert fo.mcx_analytics_close_hm("GOLD", date(2026, 7, 1)) == (23, 30)


def test_agri_has_no_time_value_after_its_close_on_expiry_day():
    ref = datetime(2026, 12, 18, 18, 0, tzinfo=IST)
    assert days_to_expiry(DAY, ref=ref, close_time=fo.mcx_analytics_close_hm("COTTON", DAY)) == 0
    assert days_to_expiry(DAY, ref=ref, close_time=fo.mcx_analytics_close_hm("CRUDEOIL", DAY)) > 0


def test_agri_set_matches_the_screen():
    block = re.search(r"MCX_AGRI_COMMODITIES = new Set\(\[(.*?)\]\)", FRONTEND_ROOTS.read_text(), re.S)
    assert set(re.findall(r"'([A-Z]+)'", block.group(1))) == set(fo.MCX_AGRI_ROOTS)


def test_analytics_routes_use_the_one_mcx_close():
    src = "\n".join(l for l in inspect.getsource(options).splitlines()
                    if not l.lstrip().startswith("#"))
    assert "mcx_non_agri_close_time(" not in src
    assert src.count("mcx_analytics_close_hm(") == 3
