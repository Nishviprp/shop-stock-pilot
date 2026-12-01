"""True-profit math checked by hand."""

from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import pytest

from shopstock.analytics import profit_report
from shopstock.engine.profit import ETSY_LISTING_FEE, FeeSettings, allocate, profit_by_product, summarize
from shopstock.models import AdSpend, Order, OrderLine, Product


def frames(orders, lines, products=None, ads=None):
    o = pd.DataFrame(orders).set_index("id")
    for c in ("shipping_cost", "fees"):
        if c not in o:
            o[c] = None
        o[c] = o[c].astype(float)
    ln = pd.DataFrame(lines)
    for c, d in (("line_discount", 0.0), ("unit_cost", None)):
        if c not in ln:
            ln[c] = d
    p = pd.DataFrame(products or [], columns=["sku", "cost", "name"]).set_index("sku")
    a = pd.DataFrame(ads or [], columns=["sku", "amount"])
    return ln, o, p, a


def order(
    id_=1, platform="shopify", subtotal=100.0, discount=0.0, ship_charged=0.0, ship_cost=None, tax=0.0, refunded=0.0, fees=None
):
    return dict(
        id=id_,
        platform=platform,
        subtotal=subtotal,
        discount=discount,
        shipping_charged=ship_charged,
        shipping_cost=ship_cost,
        tax=tax,
        total=subtotal - discount + ship_charged + tax,
        refunded=refunded,
        fees=fees,
    )


def test_single_line_order_by_hand():
    ln, o, p, a = frames(
        [order(subtotal=100, discount=10, ship_charged=5, ship_cost=8, tax=6)],
        [dict(order_id=1, sku="A", quantity=2, unit_price=50)],
        [("A", 20.0, "Mug")],
    )
    df = allocate(ln, o, p, a, FeeSettings(2.9, 0.30))
    r = df.iloc[0]
    assert r.revenue == 100
    assert r.discounts == 10
    assert r.cogs == 40
    assert r.fees == pytest.approx(101 * 0.029 + 0.30)  # fee on what the customer paid (incl. tax+shipping)
    assert r.shipping == pytest.approx(3)  # $8 label − $5 charged
    assert r.net_profit == pytest.approx(100 - 10 - 40 - (101 * 0.029 + 0.30) - 3)


def test_order_costs_split_by_revenue_and_units():
    ln, o, p, a = frames(
        [order(subtotal=100, discount=20, ship_cost=10, fees=4.0)],
        [dict(order_id=1, sku="A", quantity=1, unit_price=75), dict(order_id=1, sku="B", quantity=3, unit_price=25 / 3)],
        [("A", 10.0, "a"), ("B", 1.0, "b")],
    )
    df = allocate(ln, o, p, a, FeeSettings()).set_index("sku")
    assert df.loc["A", "discounts"] == pytest.approx(15)  # 75% of revenue
    assert df.loc["B", "discounts"] == pytest.approx(5)
    assert df.loc["A", "fees"] == pytest.approx(3)  # real fee from the export, split 75/25
    assert df.loc["A", "shipping"] == pytest.approx(2.5)  # 1 of 4 units
    assert df.loc["B", "shipping"] == pytest.approx(7.5)


def test_line_discounts_take_priority():
    ln, o, p, a = frames(
        [order(subtotal=100, discount=10)],
        [
            dict(order_id=1, sku="A", quantity=1, unit_price=50, line_discount=10),
            dict(order_id=1, sku="B", quantity=1, unit_price=50, line_discount=0),
        ],
    )
    df = allocate(ln, o, p, a, FeeSettings()).set_index("sku")
    assert df.loc["A", "discounts"] == 10 and df.loc["B", "discounts"] == 0


def test_unit_cost_at_sale_beats_current_cost():
    ln, o, p, a = frames([order()], [dict(order_id=1, sku="A", quantity=2, unit_price=50, unit_cost=12.0)], [("A", 99.0, "a")])
    assert allocate(ln, o, p, a, FeeSettings()).iloc[0].cogs == 24


def test_refund_reduces_revenue_capped():
    ln, o, p, a = frames(
        [order(subtotal=50, ship_charged=10, refunded=60)], [dict(order_id=1, sku="A", quantity=1, unit_price=50)]
    )
    r = allocate(ln, o, p, a, FeeSettings()).iloc[0]
    assert r.refunds == 50 and r.net_revenue == 0


def test_etsy_fees():
    ln, o, p, a = frames(
        [order(platform="etsy", subtotal=40, ship_charged=5)], [dict(order_id=1, sku="A", quantity=2, unit_price=20)]
    )
    fee = allocate(ln, o, p, a, FeeSettings()).iloc[0].fees
    expected = 45 * 0.065 + 45 * 0.03 + 0.25 + 2 * ETSY_LISTING_FEE
    assert fee == pytest.approx(expected)


def test_ads_store_wide_and_tagged():
    ln, o, p, a = frames(
        [order(1, subtotal=300)],
        [dict(order_id=1, sku="A", quantity=1, unit_price=200), dict(order_id=1, sku="B", quantity=1, unit_price=100)],
        ads=[(None, 30.0), ("B", 12.0)],
    )
    df = allocate(ln, o, p, a, FeeSettings(0, 0)).set_index("sku")
    assert df.loc["A", "ads"] == pytest.approx(20)
    assert df.loc["B", "ads"] == pytest.approx(10 + 12)


def test_default_shipping_cost_when_unknown():
    ln, o, p, a = frames([order(ship_charged=0)], [dict(order_id=1, sku="A", quantity=1, unit_price=100)])
    r = allocate(ln, o, p, a, FeeSettings(0, 0, 0, default_shipping_cost=7.5)).iloc[0]
    assert r.shipping == 7.5


def test_profit_by_product_and_summary():
    ln, o, p, a = frames(
        [order(1, subtotal=100, ship_cost=5), order(2, subtotal=10, ship_cost=8)],
        [dict(order_id=1, sku="A", quantity=1, unit_price=100), dict(order_id=2, sku="B", quantity=1, unit_price=10)],
        [("A", 30.0, "Good"), ("B", 6.0, "Loser")],
    )
    df = allocate(ln, o, p, a, FeeSettings(0, 0))
    by = profit_by_product(df, p).set_index("sku")
    assert by.loc["A", "net_profit"] == pytest.approx(65)
    assert by.loc["B", "net_profit"] == pytest.approx(-4)
    assert by.loc["B", "name"] == "Loser"
    sm = summarize(df, o)
    assert sm["orders"] == 2 and sm["net_profit"] == pytest.approx(61) and sm["aov"] == pytest.approx(55)


def test_empty():
    ln, o, p, a = frames([order()], [dict(order_id=1, sku="A", quantity=1, unit_price=1)])
    df = allocate(ln.iloc[0:0], o, p, a, FeeSettings())
    assert profit_by_product(df).empty
    assert summarize(df, o)["net_profit"] == 0


def test_profit_report_from_db(session):
    session.add(Product(sku="A", name="A", cost=10, price=40))
    o = Order(platform="csv", external_id="1", ordered_at=datetime(2026, 3, 2, 10), subtotal=40, total=40, shipping_cost=5)
    o.lines.append(OrderLine(sku="A", name="A", quantity=1, unit_price=40))
    session.add(o)
    session.add(AdSpend(day=date(2026, 3, 2), channel="Meta Ads", sku="Z", amount=7))  # SKU with no sales
    session.flush()
    r = profit_report(session, start=date(2026, 3, 1), end=date(2026, 3, 31))
    expected_fee = 40 * 0.029 + 0.30
    assert r.summary["net_profit"] == pytest.approx(40 - 10 - 5 - expected_fee - 7)
    assert "Z" in set(r.by_product["sku"])
