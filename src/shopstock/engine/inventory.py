"""Reorder math: safety stock, reorder point, reorder quantity, days of cover.

Policy: periodic review "order-up-to" with a reorder-point trigger, the standard textbook
approach (Silver, Pyke & Thomas) explained in plain words:

* Lead-time demand   = expected sales while you wait for the supplier.
* Safety stock       = z * sqrt(LT * sigma_d^2 + d^2 * sigma_LT^2)
                       (buffer for demand *and* delivery-time surprises).
* Reorder point      = lead-time demand + safety stock.
* Reorder when       stock position (on hand + on order) <= reorder point
                     or it will drop below before the next review.
* Order quantity     = cover lead time + review period + safety stock − stock position,
                       rounded up to the supplier's MOQ and case pack.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from statistics import NormalDist

from .forecast import Forecast


def z_score(service_level: float) -> float:
    """Service level (e.g. 0.95 = 95% chance of no stockout per cycle) -> z."""
    service_level = min(max(service_level, 0.5), 0.9999)
    return NormalDist().inv_cdf(service_level)


def safety_stock(
    daily_demand: float,
    sigma_daily: float,
    lead_time_days: float,
    service_level: float = 0.95,
    lead_time_std_days: float = 0.0,
) -> float:
    z = z_score(service_level)
    var = lead_time_days * sigma_daily**2 + (daily_demand**2) * (lead_time_std_days**2)
    return max(0.0, z * math.sqrt(max(var, 0.0)))


def round_order_qty(qty: float, moq: int = 1, case_pack: int = 1) -> int:
    """Round a raw order quantity up to the supplier's MOQ and case-pack multiple."""
    if qty <= 0:
        return 0
    case_pack = max(int(case_pack or 1), 1)
    moq = max(int(moq or 1), 1)
    q = max(math.ceil(qty), moq)
    return int(math.ceil(q / case_pack) * case_pack)


def eoq(annual_demand: float, order_cost: float, unit_cost: float, holding_rate: float = 0.25) -> float:
    """Economic order quantity (shown as a hint; small stores usually order by cover days)."""
    h = unit_cost * holding_rate
    if annual_demand <= 0 or order_cost <= 0 or h <= 0:
        return 0.0
    return math.sqrt(2 * annual_demand * order_cost / h)


@dataclass
class ReorderPlan:
    sku: str
    on_hand: int
    on_order: int
    avg_daily_demand: float
    lead_time_days: int
    review_period_days: int
    lead_time_demand: float
    safety_stock: float
    reorder_point: float
    target_stock: float
    order_qty: int
    should_reorder: bool
    days_of_cover: float | None
    stockout_in_days: int | None
    status: str  # out_of_stock | reorder_now | reorder_soon | ok | overstock | no_demand
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


def days_until_stockout(forecast: Forecast, stock: float, max_days: int = 365) -> int | None:
    """First day (1-based) on which cumulative forecast demand exceeds ``stock``."""
    if stock <= 0:
        return 0
    cum = 0.0
    for i in range(max_days):
        cum += forecast.daily[i] if i < len(forecast.daily) else (forecast.daily[-1] if len(forecast.daily) else 0)
        if cum > stock:
            return i + 1
    return None


def plan_reorder(
    sku: str,
    forecast: Forecast,
    on_hand: int,
    on_order: int = 0,
    lead_time_days: int = 14,
    service_level: float = 0.95,
    review_period_days: int = 14,
    moq: int = 1,
    case_pack: int = 1,
    lead_time_std_days: float = 0.0,
    overstock_days: int = 120,
) -> ReorderPlan:
    on_hand = int(on_hand or 0)
    on_order = int(on_order or 0)
    position = on_hand + on_order
    lt = max(int(lead_time_days or 0), 0)
    rp = max(int(review_period_days or 0), 0)

    avg = forecast.avg_daily(30)
    if forecast.total(90) <= 0:
        return ReorderPlan(
            sku,
            on_hand,
            on_order,
            0.0,
            lt,
            rp,
            0.0,
            0.0,
            0.0,
            0.0,
            0,
            False,
            None,
            None,
            "no_demand",
            "No sales expected — don't reorder.",
        )

    ltd = forecast.total(lt)
    ss = safety_stock(avg, forecast.sigma_daily, lt, service_level, lead_time_std_days)
    rop = ltd + ss
    # Demand over lead time + review period, plus buffer for the longer exposure window
    ss_cycle = safety_stock(avg, forecast.sigma_daily, lt + rp, service_level, lead_time_std_days)
    target = forecast.total(lt + rp) + ss_cycle

    # Reorder now if at/below ROP, or if we'll cross ROP before the next review.
    demand_until_review = forecast.total(rp)
    should = position <= rop or (position - demand_until_review) <= rop
    raw_qty = target - position if should else 0.0
    qty = round_order_qty(raw_qty, moq, case_pack) if should else 0

    cover = on_hand / avg if avg > 0 else None
    so = days_until_stockout(forecast, on_hand)

    if on_hand <= 0:
        status, reason = "out_of_stock", "Out of stock now — you're losing sales."
    elif position <= rop:
        status = "reorder_now"
        reason = (
            f"Stock ({position}) is at or below the reorder point ({rop:.0f}). "
            f"Supplier takes {lt} days; you'd run out in ~{so} days."
            if so is not None
            else f"Stock ({position}) is at or below the reorder point ({rop:.0f})."
        )
    elif should:
        status = "reorder_soon"
        reason = f"Will hit the reorder point ({rop:.0f}) before your next check in {rp} days."
    elif cover is not None and cover > overstock_days:
        status = "overstock"
        reason = f"{cover:.0f} days of stock on hand (more than {overstock_days})."
    else:
        status, reason = "ok", "Enough stock until the next review."

    return ReorderPlan(
        sku=sku,
        on_hand=on_hand,
        on_order=on_order,
        avg_daily_demand=round(avg, 3),
        lead_time_days=lt,
        review_period_days=rp,
        lead_time_demand=round(ltd, 1),
        safety_stock=round(ss, 1),
        reorder_point=round(rop, 1),
        target_stock=round(target, 1),
        order_qty=qty,
        should_reorder=bool(should),
        days_of_cover=round(cover, 1) if cover is not None else None,
        stockout_in_days=so,
        status=status,
        reason=reason,
    )
