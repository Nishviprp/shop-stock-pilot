"""Glue between the database and the forecasting / reorder engine."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import Settings, get_settings
from .db import all_settings
from .engine.forecast import Forecast, forecast_demand, to_daily
from .engine.inventory import plan_reorder
from .models import Order, OrderLine, Product, Supplier

EXCLUDED_STATUSES = ("cancelled", "canceled", "voided")

# Settings the owner can change in the UI (stored in the DB, override env defaults)
POLICY_KEYS = {
    "service_level": float,
    "review_period_days": int,
    "default_lead_time_days": int,
    "overstock_days": int,
    "dead_stock_days": int,
    "history_days": int,
    "payment_fee_pct": float,
    "payment_fee_fixed": float,
    "platform_fee_pct": float,
    "default_shipping_cost": float,
    "store_name": str,
    "currency": str,
    "forecast_engine": str,
}


def effective_settings(session: Session, base: Settings | None = None) -> Settings:
    base = base or get_settings()
    stored = all_settings(session)
    changes = {}
    for key, typ in POLICY_KEYS.items():
        if key in stored and stored[key] != "":
            try:
                changes[key] = typ(stored[key])
            except ValueError:
                continue
    return replace(base, **changes)


def latest_order_date(session: Session) -> date | None:
    v = session.scalar(select(func.max(Order.ordered_at)))
    return v.date() if v else None


def resolve_as_of(session: Session, as_of: date | None = None) -> date:
    """Analysis date: given date, else latest order date, else today."""
    if as_of:
        return as_of
    return latest_order_date(session) or date.today()


def sales_frame(session: Session, since: date | None = None, until: date | None = None) -> pd.DataFrame:
    """One row per order line: date, sku, quantity, unit_price, line_discount, order fields."""
    q = (
        select(
            Order.id.label("order_id"),
            Order.platform,
            Order.ordered_at,
            Order.status,
            OrderLine.sku,
            OrderLine.name,
            OrderLine.quantity,
            OrderLine.unit_price,
            OrderLine.discount.label("line_discount"),
            OrderLine.unit_cost,
        )
        .join(OrderLine, OrderLine.order_id == Order.id)
        .where(Order.status.notin_(EXCLUDED_STATUSES))
    )
    if since:
        q = q.where(Order.ordered_at >= pd.Timestamp(since).to_pydatetime())
    if until:
        q = q.where(Order.ordered_at < pd.Timestamp(until + timedelta(days=1)).to_pydatetime())
    rows = session.execute(q).all()
    cols = ["order_id", "platform", "ordered_at", "status", "sku", "name", "quantity", "unit_price", "line_discount", "unit_cost"]
    df = pd.DataFrame(rows, columns=cols)
    if df.empty:
        df["date"] = pd.Series(dtype="datetime64[ns]")
        return df
    df["ordered_at"] = pd.to_datetime(df["ordered_at"])
    df["date"] = df["ordered_at"].dt.normalize()
    return df


@dataclass
class PlanResult:
    as_of: date
    table: pd.DataFrame  # one row per active product
    forecasts: dict[str, Forecast]
    history: dict[str, pd.Series]


def build_plan(session: Session, as_of: date | None = None, horizon: int = 180, settings: Settings | None = None) -> PlanResult:
    s = settings or effective_settings(session)
    as_of = resolve_as_of(session, as_of)
    since = as_of - timedelta(days=s.history_days)
    sales = sales_frame(session, since=since, until=as_of)
    by_sku = {k: g for k, g in sales.groupby("sku")} if not sales.empty else {}

    products = session.scalars(select(Product).where(Product.active.is_(True)).order_by(Product.sku)).all()
    suppliers = {sup.id: sup for sup in session.scalars(select(Supplier))}

    rows, forecasts, histories = [], {}, {}
    as_of_ts = pd.Timestamp(as_of)
    for p in products:
        g = by_sku.get(p.sku)
        hist = to_daily(g, end=as_of_ts) if g is not None and not g.empty else pd.Series(dtype=float)
        fc = forecast_demand(hist, horizon=horizon, as_of=as_of_ts, engine=s.forecast_engine)
        sup: Supplier | None = suppliers.get(p.supplier_id) if p.supplier_id else None
        lt = p.lead_time_days if p.lead_time_days is not None else (sup.lead_time_days if sup else s.default_lead_time_days)
        moq = p.moq if p.moq is not None else (sup.moq if sup else 1)
        pack = sup.case_pack if sup else 1
        lt_std = sup.lead_time_std_days if sup else 0.0
        plan = plan_reorder(
            p.sku,
            fc,
            p.on_hand,
            p.on_order,
            lead_time_days=lt,
            service_level=s.service_level,
            review_period_days=s.review_period_days,
            moq=moq,
            case_pack=pack,
            lead_time_std_days=lt_std,
            overstock_days=s.overstock_days,
        )
        last_sale = g["date"].max().date() if g is not None and not g.empty else None

        def sold(days: int, _g=g) -> int:
            if _g is None or _g.empty:
                return 0
            return int(_g.loc[_g["date"] > as_of_ts - pd.Timedelta(days=days), "quantity"].sum())

        row = plan.to_dict()
        row.update(
            name=p.name,
            category=p.category,
            supplier=sup.name if sup else "",
            supplier_id=sup.id if sup else None,
            price=p.price,
            cost=p.cost,
            method=fc.method,
            forecast_30=round(fc.total(30), 1),
            forecast_90=round(fc.total(90), 1),
            units_sold_30=sold(30),
            units_sold_90=sold(90),
            units_sold_365=sold(365),
            last_sale=last_sale,
            days_since_last_sale=(as_of - last_sale).days if last_sale else None,
            inventory_value=round(p.on_hand * (p.cost or 0.0), 2),
            order_value=round(plan.order_qty * (p.cost or 0.0), 2),
        )
        rows.append(row)
        forecasts[p.sku] = fc
        histories[p.sku] = hist

    table = pd.DataFrame(rows)
    if not table.empty:
        first = [
            "sku",
            "name",
            "status",
            "on_hand",
            "on_order",
            "order_qty",
            "order_value",
            "days_of_cover",
            "stockout_in_days",
            "avg_daily_demand",
            "forecast_30",
            "reorder_point",
            "safety_stock",
            "lead_time_days",
            "supplier",
            "reason",
        ]
        table = table[first + [c for c in table.columns if c not in first]]
        table = table.replace({np.nan: None})
    return PlanResult(as_of, table, forecasts, histories)


STATUS_ORDER = ["out_of_stock", "reorder_now", "reorder_soon", "overstock", "ok", "no_demand"]


def reorder_list(plan: PlanResult) -> pd.DataFrame:
    t = plan.table
    if t.empty:
        return t
    t = t[t["order_qty"] > 0].copy()
    t["_rank"] = t["status"].map({s: i for i, s in enumerate(STATUS_ORDER)})
    return t.sort_values(["_rank", "stockout_in_days"], na_position="last").drop(columns="_rank")
