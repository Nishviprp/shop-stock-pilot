"""Realistic sample store: "Pine & Pour Candle Co." — a small New Jersey candle shop
selling on Shopify (+ some Etsy), with 2 years of seasonal sales, 3 suppliers and ad spend.

The data is built so the demo shows every feature: items to reorder before the holidays,
an out-of-stock bestseller, overstocked summer scents, dead stock, slow movers, a new
trending product, and products that look good on revenue but lose money after fees.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from .db import set_setting
from .models import (
    AdSpend,
    ImportLog,
    Order,
    OrderLine,
    Product,
    PurchaseOrder,
    PurchaseOrderLine,
    Setting,
    Supplier,
)

STORE_NAME = "Pine & Pour Candle Co. (demo)"
NJ_TAX = 0.06625


@dataclass
class DemoProduct:
    sku: str
    name: str
    category: str
    price: float
    cost: float
    base: float  # average units/day
    season: str  # flat | gifting | holiday | summer | spring
    supplier: int  # index into SUPPLIERS
    cover_days: float  # stock on hand expressed in days of recent sales (set after simulation)
    launched_days_ago: int | None = None
    stopped_days_ago: int | None = None
    fixed_stock: int | None = None
    on_order: int = 0


SUPPLIERS = [
    dict(
        name="Garden State Wax Supply",
        email="orders@gardenstatewax.example",
        contact_name="Maria Lopez",
        lead_time_days=10,
        lead_time_std_days=2,
        moq=24,
        case_pack=12,
        notes="Local (Newark, NJ). Net 30.",
    ),
    dict(
        name="Blue Ridge Glassworks",
        email="sales@blueridgeglass.example",
        contact_name="Tom Becker",
        lead_time_days=21,
        lead_time_std_days=4,
        moq=48,
        case_pack=24,
        notes="Vessels, diffusers, accessories.",
    ),
    dict(
        name="Pacific Fragrance Imports",
        email="po@pacificfragrance.example",
        contact_name="Kenji Mori",
        lead_time_days=45,
        lead_time_std_days=10,
        moq=100,
        case_pack=50,
        min_order_value=1500,
        notes="Ships from overseas — order early for Q4.",
    ),
]

PRODUCTS = [
    DemoProduct("PP-C-BAL-8", "Balsam Fir Candle 8oz", "Candles", 32, 8.40, 2.2, "holiday", 0, 6),
    DemoProduct("PP-C-PUM-8", "Pumpkin Spice Candle 8oz", "Candles", 32, 8.20, 2.0, "holiday", 0, 12, on_order=96),
    DemoProduct("PP-C-CIN-8", "Cinnamon Clove Candle 8oz", "Candles", 32, 8.30, 1.6, "holiday", 0, 0, fixed_stock=0),
    DemoProduct("PP-C-VAN-8", "Vanilla Bean Candle 8oz", "Candles", 28, 7.10, 2.6, "gifting", 0, 26),
    DemoProduct("PP-C-LAV-8", "Lavender Fields Candle 8oz", "Candles", 28, 7.00, 1.8, "spring", 0, 45),
    DemoProduct("PP-C-SEA-8", "Sea Salt & Driftwood Candle 8oz", "Candles", 30, 7.60, 1.7, "summer", 0, 260),
    DemoProduct("PP-C-CIT-8", "Citrus Grove Candle 8oz", "Candles", 30, 7.50, 1.3, "summer", 0, 300),
    DemoProduct("PP-C-FIG-8", "Fig & Cassis Candle 8oz", "Candles", 34, 8.90, 1.9, "gifting", 0, 15, launched_days_ago=110),
    DemoProduct(
        "PP-C-PAT-8", "Patchouli Dream Candle 8oz", "Candles", 30, 7.40, 0.6, "flat", 0, 0, stopped_days_ago=160, fixed_stock=140
    ),
    DemoProduct("PP-C-BAL-16", "Balsam Fir Candle 16oz", "Candles", 48, 12.80, 0.9, "holiday", 1, 14),
    DemoProduct("PP-C-VAN-16", "Vanilla Bean Candle 16oz", "Candles", 44, 11.60, 0.8, "gifting", 1, 60),
    DemoProduct("PP-W-BAL", "Balsam Fir Wax Melts", "Wax Melts", 12, 2.90, 1.4, "holiday", 0, 30),
    DemoProduct("PP-W-VAN", "Vanilla Bean Wax Melts", "Wax Melts", 12, 2.80, 1.1, "gifting", 0, 50),
    DemoProduct("PP-W-SEA", "Sea Salt Wax Melts", "Wax Melts", 12, 2.85, 0.7, "summer", 0, 210),
    DemoProduct("PP-D-EUC", "Eucalyptus Reed Diffuser", "Diffusers", 34, 9.20, 0.9, "spring", 1, 55),
    DemoProduct("PP-D-AMB", "Amber Woods Reed Diffuser", "Diffusers", 38, 10.10, 0.8, "gifting", 1, 40),
    DemoProduct("PP-D-REF", "Diffuser Refill 200ml", "Diffusers", 18, 4.60, 0.5, "flat", 1, 90),
    DemoProduct("PP-A-SNF", "Brass Candle Snuffer", "Accessories", 18, 5.10, 0.15, "gifting", 1, 400),
    DemoProduct("PP-A-TRM", "Wick Trimmer", "Accessories", 16, 4.30, 0.25, "gifting", 1, 180),
    DemoProduct("PP-A-MAT", "Matches in Glass Jar", "Accessories", 9, 3.80, 0.9, "gifting", 1, 35),
    DemoProduct("PP-G-HOL", "Holiday Gift Set (3 mini candles)", "Gift Sets", 64, 21.50, 1.0, "holiday", 2, 20),
    DemoProduct("PP-G-SPA", "Spa Day Gift Set", "Gift Sets", 58, 19.80, 0.4, "spring", 2, 150),
    DemoProduct("PP-C-TRV", "Travel Tin Candle 4oz", "Candles", 14, 5.90, 1.2, "flat", 2, 70),
    # Sells a lot, but thin margin once fees, shipping and discounts are counted:
    DemoProduct("PP-C-MINI", "Mini Votive 2oz", "Candles", 8, 3.60, 1.5, "flat", 2, 40),
]


def _season_factor(kind: str, d: pd.DatetimeIndex) -> np.ndarray:
    doy = d.dayofyear.to_numpy()
    month = d.month.to_numpy()
    if kind == "holiday":
        # ramps from mid-Sept, peaks early Dec, near zero in summer
        x = np.exp(-((doy - 340) ** 2) / (2 * 35**2)) * 4.5 + np.exp(-((doy + 25) ** 2) / (2 * 20**2)) * 1.5
        return 0.25 + x
    if kind == "summer":
        return 0.35 + 1.9 * np.exp(-((doy - 196) ** 2) / (2 * 40**2))
    if kind == "spring":
        return 0.7 + 0.9 * np.exp(-((doy - 120) ** 2) / (2 * 35**2)) + 0.4 * (month == 12)
    if kind == "gifting":
        return (
            0.85
            + 1.6 * np.exp(-((doy - 345) ** 2) / (2 * 18**2))
            + 0.6 * np.exp(-((doy - 44) ** 2) / 50)
            + 0.4 * np.exp(-((doy - 130) ** 2) / 40)
        )  # Valentine's + Mother's Day
    return np.ones(len(d))


def _dow_factor(d: pd.DatetimeIndex) -> np.ndarray:
    return np.array([1.15, 1.05, 1.0, 0.95, 0.9, 0.9, 1.05])[d.dayofweek.to_numpy()]


def clear_data(session: Session) -> None:
    for model in (PurchaseOrderLine, PurchaseOrder, OrderLine, Order, AdSpend, Product, Supplier, ImportLog, Setting):
        session.execute(delete(model))
    session.flush()


def load_demo(session: Session, as_of: date | None = None, days: int = 730, seed: int = 42) -> dict:
    """Wipe the database and load the demo store. Returns counts."""
    as_of = as_of or date.today()
    rng = np.random.default_rng(seed)
    clear_data(session)

    sup_rows = []
    for i, s in enumerate(SUPPLIERS, start=1):
        sup_rows.append({"id": i, "lead_time_std_days": 0.0, "min_order_value": 0.0, "notes": "", **s})
    session.execute(insert(Supplier), sup_rows)

    start = pd.Timestamp(as_of) - pd.Timedelta(days=days - 1)
    idx = pd.date_range(start, pd.Timestamp(as_of), freq="D")
    t_years = (np.arange(len(idx)) - len(idx)) / 365.0
    growth = np.exp(0.18 * t_years)  # store grows ~18%/yr
    dow = _dow_factor(idx)

    # ----- simulate units per SKU per day -------------------------------------------------------
    units = {}
    for p in PRODUCTS:
        lam = p.base * _season_factor(p.season, idx) * dow * growth
        if p.launched_days_ago is not None:
            age = np.arange(len(idx)) - (len(idx) - p.launched_days_ago)
            ramp = np.clip(age / 70.0, 0, 1.0) * (age >= 0)
            lam = lam * ramp * 1.3
        if p.stopped_days_ago is not None:
            lam = lam * (np.arange(len(idx)) < len(idx) - p.stopped_days_ago)
        # negative-binomial-ish noise: gamma-mixed Poisson
        lam = lam * rng.gamma(4.0, 1 / 4.0, size=len(idx))
        units[p.sku] = rng.poisson(lam)

    # ----- pack units into orders ---------------------------------------------------------------
    prices = {p.sku: p.price for p in PRODUCTS}
    names = {p.sku: p.name for p in PRODUCTS}
    costs = {p.sku: p.cost for p in PRODUCTS}
    order_rows, line_rows = [], []
    oid, lid = 0, 0
    sh_no, etsy_no = 1001, 2100000000
    for di, day in enumerate(idx):
        pool = []
        for sku, arr in units.items():
            pool.extend([sku] * int(arr[di]))
        if not pool:
            continue
        rng.shuffle(pool)
        i = 0
        while i < len(pool):
            k = int(rng.choice([1, 1, 1, 2, 2, 3]))
            items = pool[i : i + k]
            i += k
            qty: dict[str, int] = {}
            for sku in items:
                qty[sku] = qty.get(sku, 0) + 1
            oid += 1
            platform = "etsy" if rng.random() < 0.18 else "shopify"
            if platform == "shopify":
                ext = f"#{sh_no}"
                sh_no += 1
            else:
                ext = str(etsy_no)
                etsy_no += int(rng.integers(1, 40))
            subtotal = sum(prices[s] * q for s, q in qty.items())
            disc_rate = float(rng.choice([0.1, 0.15, 0.2])) if rng.random() < 0.22 else 0.0
            if day.month == 11 and 24 <= day.day <= 30:  # Black Friday week
                disc_rate = max(disc_rate, 0.2)
            discount = round(subtotal * disc_rate, 2)
            n_items = sum(qty.values())
            shipping_charged = 0.0 if subtotal - discount >= 50 else 6.95
            shipping_cost = round(5.20 + 0.85 * n_items + float(rng.normal(0, 0.4)), 2)
            tax = round((subtotal - discount) * NJ_TAX * (0.35 if platform == "shopify" else 0.3), 2)
            total = round(subtotal - discount + shipping_charged + tax, 2)
            refunded = total if rng.random() < 0.02 else 0.0
            ts = datetime(day.year, day.month, day.day, int(rng.integers(7, 23)), int(rng.integers(0, 60)))
            order_rows.append(
                dict(
                    id=oid,
                    platform=platform,
                    external_id=ext,
                    ordered_at=ts,
                    status="refunded" if refunded else "paid",
                    subtotal=round(subtotal, 2),
                    discount=discount,
                    shipping_charged=shipping_charged,
                    shipping_cost=max(shipping_cost, 4.0),
                    tax=tax,
                    total=total,
                    refunded=refunded,
                    fees=None,
                    currency="USD",
                )
            )
            for sku, q in qty.items():
                lid += 1
                line_rows.append(
                    dict(
                        id=lid,
                        order_id=oid,
                        sku=sku,
                        name=names[sku],
                        quantity=q,
                        unit_price=prices[sku],
                        discount=round(prices[sku] * q * disc_rate, 2),
                        unit_cost=costs[sku],
                    )
                )

    for chunk in range(0, len(order_rows), 5000):
        session.execute(insert(Order), order_rows[chunk : chunk + 5000])
    for chunk in range(0, len(line_rows), 5000):
        session.execute(insert(OrderLine), line_rows[chunk : chunk + 5000])

    # ----- products with stock levels -----------------------------------------------------------
    prod_rows = []
    for i, p in enumerate(PRODUCTS, start=1):
        # recent selling rate: 3 weeks for fast sellers, 90 days for slow ones (avoids a random zero streak)
        arr = units[p.sku]
        recent = arr[-21:].mean() if arr[-21:].sum() >= 10 else arr[-90:].mean()
        on_hand = p.fixed_stock if p.fixed_stock is not None else max(int(round(recent * p.cover_days)), 1)
        prod_rows.append(
            dict(
                id=i,
                sku=p.sku,
                name=p.name,
                category=p.category,
                price=p.price,
                cost=p.cost,
                on_hand=max(on_hand, 0),
                on_order=p.on_order,
                supplier_id=p.supplier + 1,
                lead_time_days=None,
                moq=None,
                platform="shopify",
                external_id=p.sku.lower(),
                active=True,
            )
        )
    session.execute(insert(Product), prod_rows)

    # ----- ad spend -----------------------------------------------------------------------------
    ad_rows = []
    holiday = _season_factor("holiday", idx)
    for di, day in enumerate(idx):
        meta = 22 + 10 * holiday[di] / 4.75 * 4 + float(rng.normal(0, 3))
        google = 12 + 3 * holiday[di] + float(rng.normal(0, 2))
        ad_rows.append(dict(day=day.date(), channel="Meta Ads", sku=None, amount=round(max(meta, 0), 2)))
        ad_rows.append(dict(day=day.date(), channel="Google Ads", sku=None, amount=round(max(google, 0), 2)))
        if (pd.Timestamp(as_of) - day).days < 110:
            ad_rows.append(dict(day=day.date(), channel="Meta Ads", sku="PP-C-FIG-8", amount=round(14 + rng.normal(0, 2), 2)))
        # an over-promoted product: lots of ad money for few sales
        ad_rows.append(dict(day=day.date(), channel="Meta Ads", sku="PP-G-SPA", amount=round(9 + rng.normal(0, 1.5), 2)))
    session.execute(insert(AdSpend), ad_rows)

    # ----- one open purchase order (matches on_order) ---------------------------------------------
    po = PurchaseOrder(
        number="PO-1001", supplier_id=1, status="sent", expected_at=as_of + timedelta(days=6), notes="Pre-holiday top-up"
    )
    po.lines.append(PurchaseOrderLine(sku="PP-C-PUM-8", name="Pumpkin Spice Candle 8oz", quantity=96, unit_cost=8.20))
    session.add(po)

    set_setting(session, "store_name", STORE_NAME)
    set_setting(session, "currency", "USD")
    set_setting(session, "demo_mode", "1")
    set_setting(session, "demo_as_of", as_of.isoformat())
    set_setting(session, "default_shipping_cost", "0")
    session.flush()
    return {
        "orders": len(order_rows),
        "lines": len(line_rows),
        "products": len(prod_rows),
        "suppliers": len(sup_rows),
        "ad_days": len(idx),
        "as_of": as_of.isoformat(),
        "units": int(sum(int(a.sum()) for a in units.values())),
    }


def demo_mode(session: Session) -> bool:
    from .db import get_setting

    return get_setting(session, "demo_mode") == "1"


__all__ = ["load_demo", "clear_data", "demo_mode", "STORE_NAME", "PRODUCTS", "SUPPLIERS"]
