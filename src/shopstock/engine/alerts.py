"""Turn the reorder plan (+ profit) into plain-English alerts, ranked by money at stake."""

from __future__ import annotations

from dataclasses import asdict, dataclass

import pandas as pd

SEVERITY_RANK = {"critical": 0, "warning": 1, "info": 2}


@dataclass
class Alert:
    kind: str  # stockout | stockout_risk | overstock | dead_stock | slow_mover | losing_money
    severity: str  # critical | warning | info
    sku: str
    name: str
    title: str
    message: str
    action: str
    money_at_stake: float  # lost sales or cash tied up, in store currency

    def to_dict(self) -> dict:
        return asdict(self)


def _num(v, default=0.0) -> float:
    try:
        if v is None or pd.isna(v):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def build_alerts(
    plan: pd.DataFrame,
    profit: pd.DataFrame | None = None,
    overstock_days: int = 120,
    dead_stock_days: int = 90,
    currency: str = "$",
) -> list[Alert]:
    alerts: list[Alert] = []
    if plan is None or plan.empty:
        return alerts
    for _, r in plan.iterrows():
        sku, name = r["sku"], r.get("name") or r["sku"]
        price, cost = _num(r.get("price")), _num(r.get("cost"))
        on_hand, avg = _num(r.get("on_hand")), _num(r.get("avg_daily_demand"))
        lt = int(_num(r.get("lead_time_days")))
        status = r.get("status")
        stockout_in = r.get("stockout_in_days")
        stockout_in = None if stockout_in is None or pd.isna(stockout_in) else int(stockout_in)
        cash = on_hand * cost
        since = r.get("days_since_last_sale")
        since = None if since is None or pd.isna(since) else int(since)

        if status == "out_of_stock":
            lost = avg * lt * price
            alerts.append(
                Alert(
                    "stockout",
                    "critical",
                    sku,
                    name,
                    f"{name} is out of stock",
                    f"You sell about {avg:.1f} a day. Restock takes {lt} days — that's roughly "
                    f"{currency}{lost:,.0f} in missed sales.",
                    f"Order {int(_num(r.get('order_qty')))} from {r.get('supplier') or 'your supplier'} today.",
                    round(lost, 2),
                )
            )
        elif status == "reorder_now" and stockout_in is not None and stockout_in < lt:
            gap = max(lt - stockout_in, 0)
            lost = avg * gap * price
            alerts.append(
                Alert(
                    "stockout_risk",
                    "critical",
                    sku,
                    name,
                    f"{name} will run out before new stock arrives",
                    f"About {stockout_in} days of stock left, supplier needs {lt} days.",
                    f"Order {int(_num(r.get('order_qty')))} now (consider faster shipping).",
                    round(lost, 2),
                )
            )
        elif status == "reorder_now":
            alerts.append(
                Alert(
                    "stockout_risk",
                    "warning",
                    sku,
                    name,
                    f"Reorder {name}",
                    f"Stock is at the reorder point — about {stockout_in} days left."
                    if stockout_in
                    else "Stock is at the reorder point.",
                    f"Order {int(_num(r.get('order_qty')))} this week.",
                    round(avg * 7 * price, 2),
                )
            )

        if on_hand > 0 and (since is None or since >= dead_stock_days):
            when = "never sold" if since is None else f"no sales in {since} days"
            alerts.append(
                Alert(
                    "dead_stock",
                    "warning",
                    sku,
                    name,
                    f"{name}: dead stock",
                    f"{int(on_hand)} units ({when}) tie up {currency}{cash:,.0f} of cash.",
                    "Bundle it, discount it, or return it to the supplier.",
                    round(cash, 2),
                )
            )
            continue
        cover = r.get("days_of_cover")
        cover = None if cover is None or pd.isna(cover) else float(cover)
        if cover is not None and cover > overstock_days and on_hand > 0:
            excess = max(on_hand - avg * overstock_days, 0) * cost
            alerts.append(
                Alert(
                    "overstock",
                    "info" if excess < 250 else "warning",
                    sku,
                    name,
                    f"{name}: overstocked",
                    f"{cover:.0f} days of stock on hand; about {currency}{excess:,.0f} more than you need.",
                    "Pause reorders; consider a promotion.",
                    round(excess, 2),
                )
            )
            continue
        sold90 = _num(r.get("units_sold_90"))
        if on_hand > 0 and sold90 > 0 and sold90 / (sold90 + on_hand) < 0.25 and status not in ("reorder_now", "reorder_soon"):
            alerts.append(
                Alert(
                    "slow_mover",
                    "info",
                    sku,
                    name,
                    f"{name} is a slow mover",
                    f"Sold {int(sold90)} in 90 days but {int(on_hand)} in stock "
                    f"({sold90 / (sold90 + on_hand) * 100:.0f}% sell-through).",
                    "Order smaller quantities next time.",
                    round(cash, 2),
                )
            )

    if profit is not None and not profit.empty:
        for _, p in profit.iterrows():
            if _num(p.get("net_profit")) < 0 and _num(p.get("net_revenue")) > 0:
                fees = _num(p.get("fees")) + _num(p.get("shipping")) + _num(p.get("ads"))
                alerts.append(
                    Alert(
                        "losing_money",
                        "warning",
                        p["sku"],
                        p.get("name") or p["sku"],
                        f"{p.get('name') or p['sku']} loses money",
                        f"Revenue {currency}{_num(p['net_revenue']):,.0f}, but after cost, fees, shipping and ads "
                        f"you lost {currency}{-_num(p['net_profit']):,.0f} ({currency}{fees:,.0f} in fees/shipping/ads).",
                        "Raise the price, cut its ads, or only sell it in bundles.",
                        round(-_num(p["net_profit"]), 2),
                    )
                )
    alerts.sort(key=lambda a: (SEVERITY_RANK[a.severity], -a.money_at_stake))
    return alerts


def alerts_frame(alerts: list[Alert]) -> pd.DataFrame:
    return pd.DataFrame(
        [a.to_dict() for a in alerts], columns=["severity", "kind", "sku", "name", "title", "message", "action", "money_at_stake"]
    )
