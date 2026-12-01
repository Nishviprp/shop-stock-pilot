"""Shopify + WooCommerce sync against mocked APIs (no network)."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest
from sqlalchemy import func, select

from shopstock.config import Settings
from shopstock.connectors import ShopifyError, WooError, sync_shopify, sync_woocommerce
from shopstock.models import Order, Product


def money(x):
    return {"shopMoney": {"amount": str(x)}}


SHOPIFY_VARIANTS = {
    "data": {
        "productVariants": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [
                {
                    "sku": "MUG-1",
                    "title": "Default Title",
                    "price": "18.00",
                    "inventoryQuantity": 40,
                    "product": {
                        "title": "Camp Mug",
                        "productType": "Mugs",
                        "vendor": "Acme",
                        "status": "ACTIVE",
                        "handle": "camp-mug",
                    },
                    "inventoryItem": {"unitCost": {"amount": "6.5"}},
                },
                {
                    "sku": "TEE-M",
                    "title": "M",
                    "price": "25.00",
                    "inventoryQuantity": 12,
                    "product": {
                        "title": "Logo Tee",
                        "productType": "Apparel",
                        "vendor": "Acme",
                        "status": "ACTIVE",
                        "handle": "logo-tee",
                    },
                    "inventoryItem": {"unitCost": None},
                },
            ],
        }
    }
}


def shopify_orders_page(page: int):
    nodes = [
        {
            "name": f"#{1000 + page}",
            "createdAt": f"2026-11-0{page}T15:00:00Z",
            "cancelledAt": None,
            "displayFinancialStatus": "PAID",
            "currencyCode": "USD",
            "totalDiscountsSet": money(0),
            "totalShippingPriceSet": money(5),
            "totalTaxSet": money(2),
            "totalPriceSet": money(43),
            "totalRefundedSet": money(0),
            "lineItems": {
                "nodes": [
                    {
                        "sku": "MUG-1",
                        "name": "Camp Mug",
                        "quantity": 2,
                        "originalUnitPriceSet": money(18),
                        "totalDiscountSet": money(0),
                        "variant": {"inventoryItem": {"unitCost": {"amount": "6.5"}}},
                    },
                ]
            },
        }
    ]
    if page == 2:
        nodes.append({**nodes[0], "name": "#9999", "cancelledAt": "2026-11-02T16:00:00Z"})
    return {
        "data": {"orders": {"pageInfo": {"hasNextPage": page == 1, "endCursor": "c1" if page == 1 else None}, "nodes": nodes}}
    }


def shopify_handler(calls):
    def handler(request: httpx.Request):
        assert request.headers["X-Shopify-Access-Token"] == "shpat_test"
        assert request.url.path.endswith("/graphql.json")
        body = json.loads(request.content)
        calls.append(body["variables"])
        if "productVariants" in body["query"]:
            return httpx.Response(200, json=SHOPIFY_VARIANTS)
        page = 2 if body["variables"].get("cursor") == "c1" else 1
        return httpx.Response(200, json=shopify_orders_page(page))

    return handler


def test_shopify_sync(session):
    calls = []
    http = httpx.Client(transport=httpx.MockTransport(shopify_handler(calls)))
    st = Settings(shopify_store="acme", shopify_token="shpat_test")
    results = sync_shopify(session, st, http=http, since=date(2026, 11, 1))
    assert [r.kind for r in results] == ["products", "orders"]
    assert results[1].created == 2  # cancelled order skipped
    mug = session.scalar(select(Product).where(Product.sku == "MUG-1"))
    assert mug.on_hand == 40 and mug.cost == 6.5 and mug.supplier.name == "Acme"
    assert session.scalar(select(Product.name).where(Product.sku == "TEE-M")) == "Logo Tee – M"
    o = session.scalar(select(Order).where(Order.external_id == "#1001"))
    assert o.platform == "shopify" and o.lines[0].quantity == 2 and o.lines[0].unit_cost == 6.5
    assert any("created_at:>=2026-11-01" in (c.get("q") or "") for c in calls)
    # second sync: nothing duplicated
    sync_shopify(session, st, http=http, since=date(2026, 11, 1))
    assert session.scalar(select(func.count()).select_from(Order)) == 2


def test_shopify_errors(session):
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(ShopifyError, match="401"):
        sync_shopify(session, Settings(shopify_store="a", shopify_token="b"), http=http)
    with pytest.raises(ShopifyError, match="SHOPIFY_STORE"):
        sync_shopify(session, Settings(shopify_store="", shopify_token=""))


def test_shopify_graphql_error(session):
    http = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"errors": [{"message": "Access denied for orders"}]}))
    )
    with pytest.raises(ShopifyError, match="Access denied"):
        sync_shopify(session, Settings(shopify_store="a", shopify_token="b"), http=http)


WOO_ORDERS = [
    {
        "id": 1,
        "number": "501",
        "status": "completed",
        "date_created": "2026-11-03T10:00:00",
        "currency": "USD",
        "discount_total": "5.00",
        "shipping_total": "6.95",
        "total_tax": "2.00",
        "total": "49.95",
        "refunds": [{"total": "-10.00"}],
        "line_items": [{"sku": "CAND-1", "name": "Candle", "quantity": 2, "price": 20, "subtotal": "40.00", "total": "35.00"}],
    },
    {
        "id": 2,
        "number": "502",
        "status": "cancelled",
        "date_created": "2026-11-04T10:00:00",
        "currency": "USD",
        "discount_total": "0",
        "shipping_total": "0",
        "total_tax": "0",
        "total": "20",
        "line_items": [{"sku": "CAND-1", "name": "Candle", "quantity": 1, "price": 20, "subtotal": "20", "total": "20"}],
    },
]
WOO_PRODUCTS = [
    {
        "id": 10,
        "name": "Candle",
        "sku": "CAND-1",
        "type": "simple",
        "price": "20",
        "stock_quantity": 33,
        "manage_stock": True,
        "status": "publish",
        "categories": [{"name": "Candles"}],
        "meta_data": [{"key": "_wc_cog_cost", "value": "5.25"}],
    },
    {"id": 11, "name": "Soap", "sku": "", "type": "variable", "price": "8", "status": "publish", "categories": []},
]
WOO_VARIATIONS = [
    {
        "id": 12,
        "sku": "SOAP-L",
        "price": "8",
        "stock_quantity": 7,
        "manage_stock": True,
        "attributes": [{"option": "Lavender"}],
        "cost_of_goods_sold": {"total_value": 2.1},
    },
]


def woo_handler(request: httpx.Request):
    assert request.headers["Authorization"].startswith("Basic ")
    path = request.url.path
    if path.endswith("/orders"):
        assert request.url.params["after"].startswith("2026-11-01")
        return httpx.Response(200, json=WOO_ORDERS, headers={"X-WP-TotalPages": "1"})
    if path.endswith("/products/11/variations"):
        return httpx.Response(200, json=WOO_VARIATIONS, headers={"X-WP-TotalPages": "1"})
    if path.endswith("/products"):
        return httpx.Response(200, json=WOO_PRODUCTS, headers={"X-WP-TotalPages": "1"})
    return httpx.Response(404)


def test_woocommerce_sync(session):
    http = httpx.Client(transport=httpx.MockTransport(woo_handler))
    st = Settings(woo_url="https://shop.example", woo_key="ck_x", woo_secret="cs_y")
    results = sync_woocommerce(session, st, http=http, since=date(2026, 11, 1))
    assert results[0].created == 2 and results[1].created == 1
    candle = session.scalar(select(Product).where(Product.sku == "CAND-1"))
    assert candle.cost == 5.25 and candle.on_hand == 33 and candle.category == "Candles"
    soap = session.scalar(select(Product).where(Product.sku == "SOAP-L"))
    assert soap.name == "Soap – Lavender" and soap.cost == 2.1 and soap.on_hand == 7
    o = session.scalar(select(Order).where(Order.external_id == "501"))
    assert o.refunded == 10 and o.lines[0].discount == 5 and o.lines[0].unit_price == 20


def test_woocommerce_errors(session):
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(WooError, match="401"):
        sync_woocommerce(session, Settings(woo_url="https://x", woo_key="a", woo_secret="b"), http=http)
    with pytest.raises(WooError, match="WOO_URL"):
        sync_woocommerce(session, Settings(woo_url="", woo_key="", woo_secret=""))
