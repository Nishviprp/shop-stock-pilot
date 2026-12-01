"""True profit per product.

    net profit = revenue − discounts − refunds − COGS − payment/platform fees
                 − net shipping (label cost − shipping charged) − ad spend

Order-level amounts (discounts, refunds, fees, shipping) are spread over the order's lines by
revenue share (shipping by units). Store-wide ad spend is spread by revenue share; ad spend
tagged with a SKU goes to that SKU only.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

# Fee profiles per sales channel (US, 2026 list prices). Overridable via settings for "shopify",
# "woocommerce" and "csv" (payment_fee_pct / payment_fee_fixed / platform_fee_pct).
ETSY_TRANSACTION_PCT = 6.5  # on item price + shipping
ETSY_PAYMENT_PCT = 3.0
ETSY_PAYMENT_FIXED = 0.25
ETSY_LISTING_FEE = 0.20  # per item sold (auto-renew)


@dataclass
class FeeSettings:
    payment_fee_pct: float = 2.9
    payment_fee_fixed: float = 0.30
    platform_fee_pct: float = 0.0
    default_shipping_cost: float = 0.0


def order_fees(orders: pd.DataFrame, items_per_order: pd.Series, fees: FeeSettings) -> pd.Series:
    """Estimated payment + platform fees per order (uses the real fee when the export has it)."""
    gross = orders["total"].astype(float)
    est = gross * (fees.payment_fee_pct + fees.platform_fee_pct) / 100 + fees.payment_fee_fixed
    etsy = orders["platform"].eq("etsy")
    if etsy.any():
        items = items_per_order.reindex(orders.index).fillna(0)
        etsy_fee = (
            (orders["subtotal"] - orders["discount"] + orders["shipping_charged"]) * ETSY_TRANSACTION_PCT / 100
            + gross * ETSY_PAYMENT_PCT / 100
            + ETSY_PAYMENT_FIXED
            + items * ETSY_LISTING_FEE
        )
        est = est.where(~etsy, etsy_fee)
    est = est.where(gross > 0, 0.0)
    actual = orders["fees"]
    return actual.where(actual.notna(), est).astype(float)


def allocate(
    lines: pd.DataFrame,
    orders: pd.DataFrame,
    products: pd.DataFrame,
    ad_spend: pd.DataFrame,
    fees: FeeSettings,
) -> pd.DataFrame:
    """Return the order lines with every cost allocated to them.

    lines:    order_id, sku, quantity, unit_price, line_discount, unit_cost
    orders:   id (index), platform, subtotal, discount, shipping_charged, shipping_cost, tax, total, refunded, fees
    products: sku (index), cost
    ad_spend: sku (None = store-wide), amount
    """
    if lines.empty:
        return lines.assign(revenue=[], discounts=[], refunds=[], cogs=[], fees=[], shipping=[], ads=[], net_profit=[])
    df = lines.copy()
    df["revenue"] = df["quantity"] * df["unit_price"]
    o = orders.copy()
    rev_by_order = df.groupby("order_id")["revenue"].sum()
    units_by_order = df.groupby("order_id")["quantity"].sum()
    line_disc_by_order = df.groupby("order_id")["line_discount"].sum()

    share = (df["revenue"] / df["order_id"].map(rev_by_order).replace(0, np.nan)).fillna(0.0)
    unit_share = (df["quantity"] / df["order_id"].map(units_by_order).replace(0, np.nan)).fillna(0.0)

    # Discounts: use line discounts when given, otherwise spread the order discount.
    order_disc = df["order_id"].map(o["discount"]).fillna(0.0)
    has_line = df["order_id"].map(line_disc_by_order).fillna(0.0) > 0
    df["discounts"] = np.where(has_line, df["line_discount"], order_disc * share)

    df["refunds"] = df["order_id"].map(o["refunded"]).fillna(0.0) * share
    # Refunds include tax/shipping refunds; cap at the line's net revenue.
    df["refunds"] = np.minimum(df["refunds"], (df["revenue"] - df["discounts"]).clip(lower=0))

    cost = df["unit_cost"].where(df["unit_cost"].notna(), df["sku"].map(products["cost"]))
    df["cogs"] = df["quantity"] * cost.fillna(0.0)

    fee = order_fees(o, units_by_order, fees)
    df["fees"] = df["order_id"].map(fee).fillna(0.0) * share

    label = o["shipping_cost"].where(o["shipping_cost"].notna(), fees.default_shipping_cost)
    net_ship = label - o["shipping_charged"]
    df["shipping"] = df["order_id"].map(net_ship).fillna(0.0) * unit_share

    # Ads
    df["ads"] = 0.0
    if ad_spend is not None and not ad_spend.empty:
        tagged = ad_spend[ad_spend["sku"].notna() & ad_spend["sku"].ne("")]
        store_wide = float(ad_spend.loc[~ad_spend.index.isin(tagged.index), "amount"].sum())
        total_rev = df["revenue"].sum()
        if total_rev > 0 and store_wide:
            df["ads"] += store_wide * df["revenue"] / total_rev
        if not tagged.empty:
            by_sku = tagged.groupby("sku")["amount"].sum()
            rev_sku = df.groupby("sku")["revenue"].transform("sum").replace(0, np.nan)
            df["ads"] += (df["sku"].map(by_sku).fillna(0.0) * df["revenue"] / rev_sku).fillna(0.0)

    df["net_revenue"] = df["revenue"] - df["discounts"] - df["refunds"]
    df["gross_profit"] = df["net_revenue"] - df["cogs"]
    df["net_profit"] = df["gross_profit"] - df["fees"] - df["shipping"] - df["ads"]
    return df


def profit_by_product(
    allocated: pd.DataFrame, products: pd.DataFrame | None = None, tagged_ads_without_sales: pd.Series | None = None
) -> pd.DataFrame:
    cols = [
        "quantity",
        "revenue",
        "discounts",
        "refunds",
        "net_revenue",
        "cogs",
        "gross_profit",
        "fees",
        "shipping",
        "ads",
        "net_profit",
    ]
    if allocated.empty:
        return pd.DataFrame(columns=["sku", "name", *cols, "margin_pct", "profit_per_unit"])
    g = allocated.groupby("sku")[cols].sum()
    if tagged_ads_without_sales is not None and len(tagged_ads_without_sales):
        for sku, amt in tagged_ads_without_sales.items():
            if sku not in g.index:
                g.loc[sku] = 0.0
            g.loc[sku, "ads"] += amt
            g.loc[sku, "net_profit"] -= amt
    g["margin_pct"] = (g["net_profit"] / g["net_revenue"].replace(0, np.nan) * 100).round(1)
    g["profit_per_unit"] = (g["net_profit"] / g["quantity"].replace(0, np.nan)).round(2)
    g = g.reset_index()
    if products is not None and "name" in products:
        g.insert(1, "name", g["sku"].map(products["name"]).fillna(""))
    g[cols] = g[cols].round(2)
    return g.sort_values("net_profit", ascending=False).reset_index(drop=True)


def summarize(allocated: pd.DataFrame, orders: pd.DataFrame) -> dict[str, float]:
    if allocated.empty:
        keys = [
            "orders",
            "units",
            "revenue",
            "net_revenue",
            "cogs",
            "gross_profit",
            "fees",
            "shipping",
            "ads",
            "net_profit",
            "aov",
            "gross_margin_pct",
            "net_margin_pct",
        ]
        return dict.fromkeys(keys, 0.0)
    t = allocated[
        [
            "quantity",
            "revenue",
            "discounts",
            "refunds",
            "net_revenue",
            "cogs",
            "gross_profit",
            "fees",
            "shipping",
            "ads",
            "net_profit",
        ]
    ].sum()
    n_orders = int(allocated["order_id"].nunique())
    nr = float(t["net_revenue"])
    return {
        "orders": n_orders,
        "units": int(t["quantity"]),
        "revenue": round(float(t["revenue"]), 2),
        "discounts": round(float(t["discounts"]), 2),
        "refunds": round(float(t["refunds"]), 2),
        "net_revenue": round(nr, 2),
        "cogs": round(float(t["cogs"]), 2),
        "gross_profit": round(float(t["gross_profit"]), 2),
        "fees": round(float(t["fees"]), 2),
        "shipping": round(float(t["shipping"]), 2),
        "ads": round(float(t["ads"]), 2),
        "net_profit": round(float(t["net_profit"]), 2),
        "aov": round(nr / n_orders, 2) if n_orders else 0.0,
        "gross_margin_pct": round(float(t["gross_profit"]) / nr * 100, 1) if nr else 0.0,
        "net_margin_pct": round(float(t["net_profit"]) / nr * 100, 1) if nr else 0.0,
    }
