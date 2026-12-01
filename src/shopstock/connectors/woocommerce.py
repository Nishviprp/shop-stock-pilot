"""WooCommerce REST API v3 sync (orders + products/variations).

Setup: WordPress admin → WooCommerce → Settings → Advanced → REST API → Add key →
Permissions: **Read** → copy the Consumer key (ck_...) and secret (cs_...) into .env.
Your store must use HTTPS.
"""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import pandas as pd
from sqlalchemy.orm import Session

from ..config import Settings
from ..db import get_setting, set_setting
from ..importers.csv_import import ImportResult, import_orders, import_products


class WooError(RuntimeError):
    pass


class WooClient:
    def __init__(self, url: str, key: str, secret: str, client: httpx.Client | None = None):
        if not url or not key or not secret:
            raise WooError("Set WOO_URL, WOO_CONSUMER_KEY and WOO_CONSUMER_SECRET first.")
        self.base = url.rstrip("/") + "/wp-json/wc/v3"
        self.http = client or httpx.Client(timeout=60)
        self.auth = (key, secret)

    def get_all(self, path: str, params: dict | None = None):
        page = 1
        while True:
            r = self.http.get(
                f"{self.base}/{path.lstrip('/')}", params={"per_page": 100, "page": page, **(params or {})}, auth=self.auth
            )
            if r.status_code == 401:
                raise WooError("WooCommerce rejected the API key (401). Check key/secret and that the site uses HTTPS.")
            if r.status_code == 404:
                raise WooError("WooCommerce REST API not found (404). Check WOO_URL and that permalinks are enabled.")
            r.raise_for_status()
            items = r.json()
            yield from items
            total_pages = int(r.headers.get("X-WP-TotalPages", "1") or 1)
            if page >= total_pages or not items:
                break
            page += 1


def _cost(item: dict) -> str:
    cogs = item.get("cost_of_goods_sold")  # WooCommerce core COGS (10.x+)
    if isinstance(cogs, dict) and cogs.get("total_value") not in (None, "", 0):
        return str(cogs["total_value"])
    for m in item.get("meta_data") or []:
        if m.get("key") in ("_wc_cog_cost", "_cogs_total_value", "_purchase_price") and m.get("value") not in ("", None):
            return str(m["value"])
    return ""


def orders_frame(orders) -> pd.DataFrame:
    rows = []
    for o in orders:
        refunded = sum(abs(float(r.get("total") or 0)) for r in o.get("refunds") or [])
        base = {
            "Order ID": str(o.get("number") or o.get("id")),
            "Order Date": o.get("date_created") or "",
            "Status": o.get("status") or "",
            "Discount": o.get("discount_total") or "0",
            "Shipping Charged": o.get("shipping_total") or "0",
            "Tax": o.get("total_tax") or "0",
            "Order Total": o.get("total") or "0",
            "Refunded Amount": refunded,
            "Currency": o.get("currency") or "USD",
        }
        for li in o.get("line_items") or []:
            qty = int(li.get("quantity") or 0)
            sub, tot = float(li.get("subtotal") or 0), float(li.get("total") or 0)
            unit = (sub / qty) if qty else float(li.get("price") or 0)
            rows.append(
                {
                    **base,
                    "SKU": li.get("sku") or "",
                    "Product Name": li.get("name") or "",
                    "Quantity": qty,
                    "Unit Price": round(unit, 4),
                    "Line Discount": round(max(sub - tot, 0), 2),
                }
            )
    return pd.DataFrame(rows)


def products_frame(client: WooClient) -> pd.DataFrame:
    rows = []
    for p in client.get_all("products", {"status": "any"}):
        cat = ", ".join(c.get("name", "") for c in p.get("categories") or [])
        status = "active" if p.get("status") == "publish" else str(p.get("status"))
        if p.get("type") == "variable":
            for v in client.get_all(f"products/{p['id']}/variations"):
                opts = " / ".join(a.get("option", "") for a in v.get("attributes") or [])
                rows.append(
                    {
                        "SKU": v.get("sku") or "",
                        "Name": f"{p.get('name')} – {opts}" if opts else p.get("name"),
                        "Category": cat,
                        "Price": v.get("price") or "",
                        "Cost": _cost(v),
                        "On hand": v.get("stock_quantity") if v.get("manage_stock") else "",
                        "ID": str(v.get("id")),
                        "Status": status,
                    }
                )
        else:
            rows.append(
                {
                    "SKU": p.get("sku") or "",
                    "Name": p.get("name") or "",
                    "Category": cat,
                    "Price": p.get("price") or "",
                    "Cost": _cost(p),
                    "On hand": p.get("stock_quantity") if p.get("manage_stock") else "",
                    "ID": str(p.get("id")),
                    "Status": status,
                }
            )
    return pd.DataFrame(rows)


def sync_woocommerce(
    session: Session, settings: Settings, http: httpx.Client | None = None, since: date | None = None
) -> list[ImportResult]:
    client = WooClient(settings.woo_url, settings.woo_key, settings.woo_secret, http)
    results = []
    products = products_frame(client)
    if not products.empty:
        results.append(import_products(session, products, "woocommerce"))
    if since is None:
        last = get_setting(session, "woo_last_sync")
        since = (date.fromisoformat(last) - timedelta(days=3)) if last else date.today() - timedelta(days=settings.history_days)
    orders = orders_frame(client.get_all("orders", {"after": f"{since.isoformat()}T00:00:00", "orderby": "date", "order": "asc"}))
    results.append(import_orders(session, orders, "woocommerce") if not orders.empty else ImportResult("orders", "woocommerce"))
    set_setting(session, "woo_last_sync", date.today().isoformat())
    return results
