"""Profit + KPI reports from the database for any date range."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .engine.profit import FeeSettings, allocate, profit_by_product, summarize
from .models import AdSpend, Order, Product
from .planner import EXCLUDED_STATUSES, effective_settings, resolve_as_of, sales_frame


@dataclass
class ProfitReport:
    start: date
    end: date
    summary: dict
    by_product: pd.DataFrame
    lines: pd.DataFrame  # allocated order lines
    previous: dict | None = None  # same-length previous period, for comparisons


def _orders_frame(session: Session, start: date, end: date) -> pd.DataFrame:
    q = select(Order).where(
        Order.ordered_at >= pd.Timestamp(start).to_pydatetime(),
        Order.ordered_at < pd.Timestamp(end + timedelta(days=1)).to_pydatetime(),
        Order.status.notin_(EXCLUDED_STATUSES),
    )
    rows = [
        dict(
            id=o.id,
            platform=o.platform,
            ordered_at=o.ordered_at,
            subtotal=o.subtotal,
            discount=o.discount,
            shipping_charged=o.shipping_charged,
            shipping_cost=o.shipping_cost,
            tax=o.tax,
            total=o.total,
            refunded=o.refunded,
            fees=o.fees,
        )
        for o in session.scalars(q)
    ]
    cols = [
        "id",
        "platform",
        "ordered_at",
        "subtotal",
        "discount",
        "shipping_charged",
        "shipping_cost",
        "tax",
        "total",
        "refunded",
        "fees",
    ]
    df = pd.DataFrame(rows, columns=cols).set_index("id")
    for c in ["shipping_cost", "fees"]:
        df[c] = df[c].astype(float)
    return df


def _ads_frame(session: Session, start: date, end: date) -> pd.DataFrame:
    rows = session.execute(
        select(AdSpend.day, AdSpend.channel, AdSpend.sku, AdSpend.amount).where(AdSpend.day >= start, AdSpend.day <= end)
    ).all()
    return pd.DataFrame(rows, columns=["day", "channel", "sku", "amount"])


def products_frame(session: Session) -> pd.DataFrame:
    rows = session.execute(select(Product.sku, Product.name, Product.cost, Product.price, Product.category)).all()
    return pd.DataFrame(rows, columns=["sku", "name", "cost", "price", "category"]).set_index("sku")


def fee_settings(s: Settings) -> FeeSettings:
    return FeeSettings(s.payment_fee_pct, s.payment_fee_fixed, s.platform_fee_pct, s.default_shipping_cost)


def _compute(session: Session, start: date, end: date, s: Settings, products: pd.DataFrame):
    lines = sales_frame(session, since=start, until=end)
    orders = _orders_frame(session, start, end)
    ads = _ads_frame(session, start, end)
    alloc = allocate(lines, orders, products, ads, fee_settings(s))
    tagged = ads[ads["sku"].notna()] if not ads.empty else ads
    sold = set(alloc["sku"]) if not alloc.empty else set()
    orphan = tagged[~tagged["sku"].isin(sold)].groupby("sku")["amount"].sum() if not tagged.empty else None
    summary = summarize(alloc, orders)
    if orphan is not None and len(orphan):
        summary["ads"] = round(summary["ads"] + float(orphan.sum()), 2)
        summary["net_profit"] = round(summary["net_profit"] - float(orphan.sum()), 2)
    return alloc, orphan, summary


def profit_report(
    session: Session, start: date | None = None, end: date | None = None, days: int = 30, compare: bool = True
) -> ProfitReport:
    s = effective_settings(session)
    end = end or resolve_as_of(session)
    start = start or end - timedelta(days=days - 1)
    products = products_frame(session)
    alloc, orphan, summary = _compute(session, start, end, s, products)
    by_product = profit_by_product(alloc, products, orphan)
    previous = None
    if compare:
        length = (end - start).days + 1
        p_end = start - timedelta(days=1)
        _, _, previous = _compute(session, p_end - timedelta(days=length - 1), p_end, s, products)
    return ProfitReport(start, end, summary, by_product, alloc, previous)


def daily_kpis(report: ProfitReport) -> pd.DataFrame:
    """Revenue / profit / orders per day for charts."""
    a = report.lines
    if a.empty:
        return pd.DataFrame(columns=["date", "orders", "units", "net_revenue", "gross_profit", "net_profit"])
    d = a.groupby("date").agg(
        orders=("order_id", "nunique"),
        units=("quantity", "sum"),
        net_revenue=("net_revenue", "sum"),
        gross_profit=("gross_profit", "sum"),
        net_profit=("net_profit", "sum"),
    )
    idx = pd.date_range(report.start, report.end, freq="D")
    return d.reindex(idx, fill_value=0).rename_axis("date").reset_index().round(2)


def pct_change(cur: float, prev: float | None) -> float | None:
    if prev in (None, 0):
        return None
    return round((cur - prev) / abs(prev) * 100, 1)
