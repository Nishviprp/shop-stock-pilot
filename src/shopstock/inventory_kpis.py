"""Inventory headline numbers from the reorder plan."""

from __future__ import annotations

import pandas as pd


def inventory_kpis(plan: pd.DataFrame, overstock_days: int = 120, dead_stock_days: int = 90) -> dict:
    if plan is None or plan.empty:
        return {
            "skus": 0,
            "units_on_hand": 0,
            "inventory_value": 0.0,
            "retail_value": 0.0,
            "excess_value": 0.0,
            "dead_stock_value": 0.0,
            "to_reorder": 0,
            "reorder_value": 0.0,
            "out_of_stock": 0,
            "at_risk": 0,
            "days_of_cover_median": None,
        }
    t = plan.copy()
    cost = t["cost"].fillna(0).astype(float)
    avg = t["avg_daily_demand"].fillna(0).astype(float)
    on_hand = t["on_hand"].fillna(0).astype(float)
    since = pd.to_numeric(t["days_since_last_sale"], errors="coerce")
    dead = (on_hand > 0) & (since.isna() | (since >= dead_stock_days))
    excess_units = (on_hand - avg * overstock_days).clip(lower=0)
    excess = (excess_units * cost)[~dead].sum()
    cover = pd.to_numeric(t["days_of_cover"], errors="coerce").dropna()
    return {
        "skus": int(len(t)),
        "units_on_hand": int(on_hand.sum()),
        "inventory_value": round(float((on_hand * cost).sum()), 2),
        "retail_value": round(float((on_hand * t["price"].fillna(0)).sum()), 2),
        "excess_value": round(float(excess), 2),
        "dead_stock_value": round(float((on_hand * cost)[dead].sum()), 2),
        "to_reorder": int((t["order_qty"] > 0).sum()),
        "reorder_value": round(float(t["order_value"].fillna(0).sum()), 2),
        "out_of_stock": int((t["status"] == "out_of_stock").sum()),
        "at_risk": int(t["status"].isin(["out_of_stock", "reorder_now"]).sum()),
        "days_of_cover_median": round(float(cover.median()), 1) if len(cover) else None,
    }
