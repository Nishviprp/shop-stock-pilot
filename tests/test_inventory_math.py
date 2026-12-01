"""Reorder math checked against hand-calculated textbook values."""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pytest

from shopstock.engine.forecast import Forecast
from shopstock.engine.inventory import (
    days_until_stockout,
    eoq,
    plan_reorder,
    round_order_qty,
    safety_stock,
    z_score,
)


def flat(rate: float, sigma: float, horizon: int = 180) -> Forecast:
    return Forecast(np.full(horizon, rate), sigma, "test", date(2026, 1, 1), 365)


@pytest.mark.parametrize("sl,z", [(0.90, 1.2816), (0.95, 1.6449), (0.99, 2.3263), (0.5, 0.0)])
def test_z_scores(sl, z):
    assert z_score(sl) == pytest.approx(z, abs=1e-3)


def test_safety_stock_demand_uncertainty_only():
    # z(95%)=1.645, sigma_d=4/day, LT=9 days -> 1.645 * 4 * 3 = 19.74
    assert safety_stock(10, 4, 9, 0.95) == pytest.approx(1.6449 * 12, rel=1e-3)


def test_safety_stock_with_lead_time_variability():
    # sqrt(LT*sd^2 + d^2*sLT^2) = sqrt(9*16 + 100*4) = sqrt(544)
    expected = 1.6449 * math.sqrt(9 * 16 + 100 * 4)
    assert safety_stock(10, 4, 9, 0.95, lead_time_std_days=2) == pytest.approx(expected, rel=1e-3)


def test_safety_stock_zero_when_no_variability():
    assert safety_stock(10, 0, 9, 0.95) == 0


def test_higher_service_level_means_more_safety_stock():
    assert safety_stock(5, 3, 14, 0.99) > safety_stock(5, 3, 14, 0.95) > safety_stock(5, 3, 14, 0.90)


@pytest.mark.parametrize(
    "qty,moq,pack,expected",
    [
        (0, 24, 12, 0),
        (-5, 24, 12, 0),
        (1, 24, 12, 24),
        (25, 24, 12, 36),
        (36, 24, 12, 36),
        (37.2, 1, 1, 38),
        (10, 1, 6, 12),
        (100, 48, 24, 120),
    ],
)
def test_round_order_qty(qty, moq, pack, expected):
    assert round_order_qty(qty, moq, pack) == expected


def test_eoq_textbook():
    # D=1000/yr, S=$50/order, H=25% of $20 = $5 -> sqrt(2*1000*50/5) = 141.4
    assert eoq(1000, 50, 20, 0.25) == pytest.approx(141.42, rel=1e-3)
    assert eoq(0, 50, 20) == 0


def test_reorder_point_and_quantity():
    fc = flat(10, 4)
    plan = plan_reorder("SKU", fc, on_hand=100, lead_time_days=9, service_level=0.95, review_period_days=7)
    ss = 1.6449 * 4 * 3  # 19.74
    assert plan.lead_time_demand == pytest.approx(90)
    assert plan.safety_stock == pytest.approx(ss, abs=0.1)
    assert plan.reorder_point == pytest.approx(90 + ss, abs=0.1)
    assert plan.status == "reorder_now"
    # target = demand over LT+R (160) + z*sigma*sqrt(16) = 160 + 1.6449*16 = 186.3 -> order 87
    assert plan.target_stock == pytest.approx(160 + 1.6449 * 16, abs=0.1)
    assert plan.order_qty == math.ceil(160 + 1.6449 * 16 - 100)


def test_on_order_counts_toward_position():
    fc = flat(10, 4)
    plan = plan_reorder("SKU", fc, on_hand=100, on_order=200, lead_time_days=9, review_period_days=7)
    assert plan.should_reorder is False
    assert plan.order_qty == 0


def test_reorder_soon_when_crossing_before_next_review():
    fc = flat(10, 0)  # no noise: ROP = 90
    plan = plan_reorder("SKU", fc, on_hand=150, lead_time_days=9, review_period_days=7)
    # 150 - 70 sold before next review = 80 <= 90 -> order now to avoid a gap
    assert plan.status == "reorder_soon"
    assert plan.order_qty == 160 - 150


def test_ok_and_overstock_and_out_of_stock():
    fc = flat(1, 0.5)
    assert plan_reorder("A", fc, on_hand=60, lead_time_days=7, review_period_days=7).status == "ok"
    over = plan_reorder("B", fc, on_hand=500, lead_time_days=7, overstock_days=120)
    assert over.status == "overstock" and over.order_qty == 0
    oos = plan_reorder("C", fc, on_hand=0, lead_time_days=7)
    assert oos.status == "out_of_stock" and oos.order_qty > 0 and oos.stockout_in_days == 0


def test_moq_and_case_pack_applied():
    fc = flat(1, 0.5)
    plan = plan_reorder("A", fc, on_hand=5, lead_time_days=7, review_period_days=7, moq=50, case_pack=24)
    assert plan.order_qty == 72  # raised to MOQ 50, rounded to 3 cases of 24


def test_no_demand_never_reorders():
    fc = flat(0, 0)
    plan = plan_reorder("A", fc, on_hand=0, lead_time_days=7)
    assert plan.status == "no_demand" and plan.order_qty == 0


def test_days_until_stockout():
    fc = flat(10, 0)
    assert days_until_stockout(fc, 95) == 10
    assert days_until_stockout(fc, 0) == 0
    assert days_until_stockout(flat(0, 0), 10) is None


def test_days_of_cover():
    plan = plan_reorder("A", flat(4, 1), on_hand=100, lead_time_days=7)
    assert plan.days_of_cover == pytest.approx(25)
