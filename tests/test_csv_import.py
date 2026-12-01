from __future__ import annotations

from sqlalchemy import func, select

from shopstock.importers import import_file, parse_datetime, parse_money
from shopstock.importers.columns import detect_kind
from shopstock.models import AdSpend, Order, OrderLine, Product, Supplier


def test_parse_money():
    assert parse_money("$1,234.50") == 1234.5
    assert parse_money("(12.00)") == -12.0
    assert parse_money("") == 0.0
    assert parse_money("USD 9.99") == 9.99
    assert parse_money(None) == 0.0


def test_parse_datetime_formats():
    assert parse_datetime("2026-10-01 09:14:40 -0400").hour == 9  # keeps store wall-clock time
    assert parse_datetime("10/06/26").month == 10
    assert parse_datetime("") is None
    assert parse_datetime("not a date") is None


def test_detect_kind(sample_dir):
    from shopstock.importers import read_table

    expected = {
        "shopify_orders_export.csv": "orders",
        "shopify_products_export.csv": "products",
        "woocommerce_orders_export.csv": "orders",
        "etsy_sold_order_items.csv": "orders",
        "suppliers_template.csv": "suppliers",
        "inventory_template.csv": "inventory",
        "ad_spend_template.csv": "ad_spend",
        "orders_template.csv": "orders",
    }
    for name, kind in expected.items():
        assert detect_kind(list(read_table(sample_dir / name).columns)) == kind, name


def test_shopify_orders(session, sample_dir):
    res = import_file(session, sample_dir / "shopify_orders_export.csv")
    assert res.platform == "shopify"
    assert res.created == 4  # #1005 is voided -> skipped
    assert res.skipped == 1
    o = session.scalar(select(Order).where(Order.external_id == "#1002"))
    assert len(o.lines) == 2
    assert o.discount == 4.40 and o.shipping_charged == 6.95
    assert {line.sku for line in o.lines} == {"PP-C-VAN-8", "PP-A-TRM"}
    refunded = session.scalar(select(Order).where(Order.external_id == "#1003"))
    assert refunded.refunded == 41.07
    # products were auto-created from line items (voided order's SKU is also used elsewhere)
    assert session.scalar(select(func.count()).select_from(Product)) == 6


def test_reimport_is_idempotent(session, sample_dir):
    import_file(session, sample_dir / "shopify_orders_export.csv")
    res = import_file(session, sample_dir / "shopify_orders_export.csv")
    assert res.created == 0
    assert session.scalar(select(func.count()).select_from(Order)) == 4
    assert session.scalar(select(func.count()).select_from(OrderLine)) == 6


def test_shopify_products_variants(session, sample_dir):
    res = import_file(session, sample_dir / "shopify_products_export.csv")
    assert res.created == 6
    big = session.scalar(select(Product).where(Product.sku == "PP-C-BAL-16"))
    assert big.name == "Balsam Fir Candle – 16oz"  # title carried from first variant row
    assert big.on_hand == 32 and big.cost == 12.80 and big.price == 48.0
    assert big.supplier.name == "Garden State Wax Supply"
    assert session.scalar(select(Product).where(Product.sku == "PP-C-PAT-8")).active is False
    assert session.scalar(select(Product).where(Product.sku == "PP-A-TRM")).name == "Wick Trimmer"


def test_products_update_existing(session, sample_dir):
    import_file(session, sample_dir / "shopify_orders_export.csv")
    res = import_file(session, sample_dir / "shopify_products_export.csv")
    assert res.updated >= 3
    assert session.scalar(select(Product).where(Product.sku == "PP-C-BAL-8")).cost == 8.40


def test_woocommerce_orders(session, sample_dir):
    res = import_file(session, sample_dir / "woocommerce_orders_export.csv", platform="woocommerce")
    assert res.created == 2  # cancelled order skipped
    o = session.scalar(select(Order).where(Order.external_id == "5013"))
    assert o.discount == 6.80 and o.lines[0].quantity == 2


def test_etsy_orders(session, sample_dir):
    res = import_file(session, sample_dir / "etsy_sold_order_items.csv")
    assert res.platform == "etsy" and res.created == 2
    o = session.scalar(select(Order).where(Order.external_id == "2100000101"))
    assert len(o.lines) == 2 and o.shipping_charged == 6.95  # order-level value not double counted


def test_generic_template(session, sample_dir):
    res = import_file(session, sample_dir / "orders_template.csv")
    assert res.created == 2
    o = session.scalar(select(Order).where(Order.external_id == "A-1"))
    assert o.shipping_cost == 7.10


def test_suppliers_inventory_and_ads(session, sample_dir):
    import_file(session, sample_dir / "shopify_products_export.csv")
    res = import_file(session, sample_dir / "suppliers_template.csv")
    assert res.updated == 3  # vendors already created from the products file
    sup = session.scalar(select(Supplier).where(Supplier.name == "Pacific Fragrance Imports"))
    assert sup.lead_time_days == 45 and sup.moq == 100 and sup.case_pack == 50
    assert session.scalar(select(Product).where(Product.sku == "PP-G-HOL")).supplier_id == sup.id

    import_file(session, sample_dir / "inventory_template.csv")
    p = session.scalar(select(Product).where(Product.sku == "PP-C-BAL-8"))
    assert p.on_hand == 58  # two locations summed
    assert session.scalar(select(Product).where(Product.sku == "PP-C-VAN-8")).on_order == 48

    res = import_file(session, sample_dir / "ad_spend_template.csv")
    assert res.created == 4
    assert session.scalar(select(func.sum(AdSpend.amount))) == 88.5


def test_missing_sku_uses_name(session):
    csv = b"Order ID,Order Date,Product Name,Quantity,Unit Price\n1,2026-01-01,Mystery Mug,2,10\n"
    res = import_file(session, csv, kind="orders")
    assert res.created == 1
    assert session.scalar(select(OrderLine.sku)) == "NOSKU-MYSTERY-MUG"


def test_bad_file_gives_clear_error(session):
    import pytest

    with pytest.raises(ValueError, match="Couldn't tell"):
        import_file(session, b"foo,bar\n1,2\n")


def test_windows_encoding_and_semicolons(session):
    csv = "Order ID;Order Date;SKU;Quantity;Unit Price\n1;2026-01-01;CAFÉ-1;1;€5\n".encode("cp1252")
    res = import_file(session, csv, kind="orders")
    assert res.created == 1
