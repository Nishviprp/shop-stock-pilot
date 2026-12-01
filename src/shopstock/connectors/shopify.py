"""Shopify Admin GraphQL sync (orders + product variants with stock and cost).

Setup (5 minutes, free): Shopify admin → Settings → Apps and sales channels → Develop apps →
Create an app → Admin API scopes: ``read_orders``, ``read_all_orders`` (for history older than
60 days), ``read_products``, ``read_inventory`` → Install → copy the Admin API access token
(``shpat_...``) into ``SHOPIFY_ACCESS_TOKEN``.
"""

from __future__ import annotations

import time
from datetime import date, timedelta

import httpx
import pandas as pd
from sqlalchemy.orm import Session

from ..config import Settings
from ..db import get_setting, set_setting
from ..importers.csv_import import ImportResult, import_orders, import_products

API_VERSION = "2025-10"

ORDERS_QUERY = """
query Orders($cursor: String, $q: String) {
  orders(first: 100, after: $cursor, query: $q, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      name createdAt cancelledAt displayFinancialStatus currencyCode
      totalDiscountsSet { shopMoney { amount } }
      totalShippingPriceSet { shopMoney { amount } }
      totalTaxSet { shopMoney { amount } }
      totalPriceSet { shopMoney { amount } }
      totalRefundedSet { shopMoney { amount } }
      lineItems(first: 100) {
        nodes {
          sku name quantity
          originalUnitPriceSet { shopMoney { amount } }
          totalDiscountSet { shopMoney { amount } }
          variant { inventoryItem { unitCost { amount } } }
        }
      }
    }
  }
}
"""

VARIANTS_QUERY = """
query Variants($cursor: String) {
  productVariants(first: 250, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      sku title price inventoryQuantity
      product { title productType vendor status handle }
      inventoryItem { unitCost { amount } }
    }
  }
}
"""


class ShopifyError(RuntimeError):
    pass


def _money(node: dict | None) -> str:
    try:
        return str(node["shopMoney"]["amount"])
    except (TypeError, KeyError):
        return ""


class ShopifyClient:
    def __init__(self, store: str, token: str, client: httpx.Client | None = None, api_version: str = API_VERSION):
        if not store or not token:
            raise ShopifyError("Set SHOPIFY_STORE (your-store.myshopify.com) and SHOPIFY_ACCESS_TOKEN first.")
        store = store.replace("https://", "").replace("http://", "").strip("/")
        if "." not in store:
            store = f"{store}.myshopify.com"
        self.url = f"https://{store}/admin/api/{api_version}/graphql.json"
        self.http = client or httpx.Client(timeout=60)
        self.headers = {"X-Shopify-Access-Token": token, "Content-Type": "application/json"}

    def query(self, query: str, variables: dict, retries: int = 5) -> dict:
        for attempt in range(retries):
            r = self.http.post(self.url, json={"query": query, "variables": variables}, headers=self.headers)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(2**attempt, 20))
                continue
            if r.status_code == 401:
                raise ShopifyError("Shopify rejected the access token (401). Check SHOPIFY_ACCESS_TOKEN.")
            if r.status_code == 403:
                raise ShopifyError("Access denied (403). Give the app read_orders, read_products and read_inventory scopes.")
            r.raise_for_status()
            data = r.json()
            errors = data.get("errors") or []
            if any((e.get("extensions") or {}).get("code") == "THROTTLED" for e in errors):
                time.sleep(min(2**attempt, 20))
                continue
            if errors:
                raise ShopifyError("; ".join(e.get("message", str(e)) for e in errors))
            return data["data"]
        raise ShopifyError("Shopify kept rate-limiting the request; try again in a minute.")

    def paginate(self, query: str, root: str, variables: dict | None = None):
        cursor = None
        while True:
            data = self.query(query, {**(variables or {}), "cursor": cursor})[root]
            yield from data["nodes"]
            if not data["pageInfo"]["hasNextPage"]:
                break
            cursor = data["pageInfo"]["endCursor"]


def orders_frame(nodes) -> pd.DataFrame:
    rows = []
    for o in nodes:
        status = "cancelled" if o.get("cancelledAt") else str(o.get("displayFinancialStatus") or "paid").lower()
        base = {
            "Order ID": o["name"],
            "Order Date": o["createdAt"],
            "Status": status,
            "Discount": _money(o.get("totalDiscountsSet")),
            "Shipping Charged": _money(o.get("totalShippingPriceSet")),
            "Tax": _money(o.get("totalTaxSet")),
            "Order Total": _money(o.get("totalPriceSet")),
            "Refunded Amount": _money(o.get("totalRefundedSet")),
            "Currency": o.get("currencyCode") or "USD",
        }
        for li in (o.get("lineItems") or {}).get("nodes", []):
            cost = ((li.get("variant") or {}).get("inventoryItem") or {}).get("unitCost") or {}
            rows.append(
                {
                    **base,
                    "SKU": li.get("sku") or "",
                    "Product Name": li.get("name") or "",
                    "Quantity": li.get("quantity") or 0,
                    "Unit Price": _money(li.get("originalUnitPriceSet")),
                    "Line Discount": _money(li.get("totalDiscountSet")),
                    "Unit Cost": cost.get("amount") or "",
                }
            )
    return pd.DataFrame(rows)


def variants_frame(nodes) -> pd.DataFrame:
    rows = []
    for v in nodes:
        p = v.get("product") or {}
        title = p.get("title") or ""
        if v.get("title") and v["title"] != "Default Title":
            title = f"{title} – {v['title']}"
        cost = (v.get("inventoryItem") or {}).get("unitCost") or {}
        rows.append(
            {
                "SKU": v.get("sku") or "",
                "Name": title,
                "Category": p.get("productType") or "",
                "Price": v.get("price") or "",
                "Cost": cost.get("amount") or "",
                "On hand": v.get("inventoryQuantity") if v.get("inventoryQuantity") is not None else "",
                "Supplier": p.get("vendor") or "",
                "ID": p.get("handle") or "",
                "Status": str(p.get("status") or "").lower(),
            }
        )
    return pd.DataFrame(rows)


def sync_shopify(
    session: Session, settings: Settings, http: httpx.Client | None = None, since: date | None = None
) -> list[ImportResult]:
    client = ShopifyClient(settings.shopify_store, settings.shopify_token, http)
    results = []
    products = variants_frame(client.paginate(VARIANTS_QUERY, "productVariants"))
    if not products.empty:
        results.append(import_products(session, products, "shopify"))
    if since is None:
        last = get_setting(session, "shopify_last_sync")
        since = (date.fromisoformat(last) - timedelta(days=3)) if last else date.today() - timedelta(days=settings.history_days)
    orders = orders_frame(client.paginate(ORDERS_QUERY, "orders", {"q": f"created_at:>={since.isoformat()}"}))
    if not orders.empty:
        results.append(import_orders(session, orders, "shopify"))
    else:
        results.append(ImportResult("orders", "shopify"))
    set_setting(session, "shopify_last_sync", date.today().isoformat())
    return results
