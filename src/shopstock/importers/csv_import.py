"""Import CSV exports from Shopify, WooCommerce, Etsy, or our generic templates.

Every importer is idempotent: re-importing the same file does not create duplicates
(orders are keyed by platform + order id, products/suppliers by SKU/name).
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AdSpend, ImportLog, Order, OrderLine, Product, Supplier
from .columns import KIND_FIELDS, detect_kind, map_columns, norm

CANCELLED = {"cancelled", "canceled", "voided", "void", "failed", "trash", "draft", "pending"}


@dataclass
class ImportResult:
    kind: str
    platform: str
    created: int = 0
    updated: int = 0
    skipped: int = 0
    lines: int = 0
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"{self.kind} ({self.platform}): {self.created} new, {self.updated} updated, {self.skipped} skipped"]
        if self.lines:
            parts.append(f"{self.lines} order lines")
        return "; ".join(parts)

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("kind", "platform", "created", "updated", "skipped", "lines", "warnings")}


# ---------------------------------------------------------------------------------------------
# parsing helpers
# ---------------------------------------------------------------------------------------------

_MONEY_RE = re.compile(r"[^0-9.\-]")


def parse_money(value) -> float:
    """'$1,234.50' -> 1234.5 ; '(12.00)' -> -12.0 ; '' -> 0.0"""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return 0.0 if pd.isna(value) else float(value)
    s = str(value).strip()
    if not s or s.lower() in {"nan", "none", "null", "-"}:
        return 0.0
    neg = s.startswith("(") and s.endswith(")")
    s = _MONEY_RE.sub("", s)
    try:
        v = float(s) if s not in {"", "-", "."} else 0.0
    except ValueError:
        return 0.0
    return -v if neg else v


def parse_int(value, default: int = 0) -> int:
    v = parse_money(value)
    try:
        return int(round(v))
    except (ValueError, OverflowError):
        return default


def parse_datetime(value) -> datetime | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    s = str(value).strip()
    if not s:
        return None
    ts = pd.to_datetime(s, errors="coerce", utc=False, format="mixed")
    if ts is pd.NaT or pd.isna(ts):
        return None
    if ts.tzinfo is not None:
        ts = ts.tz_localize(None)  # keep the store's wall-clock time
    return ts.to_pydatetime()


def _slug(text: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "-", str(text).upper()).strip("-")[:60] or "ITEM"


def read_table(source: str | Path | bytes | BinaryIO) -> pd.DataFrame:
    """Read a CSV (or .xlsx) into a DataFrame of strings, tolerant of BOMs and encodings."""
    name = str(source) if isinstance(source, (str, Path)) else getattr(source, "name", "")
    if isinstance(source, (str, Path)):
        raw = Path(source).read_bytes()
    elif isinstance(source, bytes):
        raw = source
    else:
        raw = source.read()
    if name.lower().endswith((".xlsx", ".xls")):
        return pd.read_excel(io.BytesIO(raw), dtype=str).fillna("")
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False, sep=None, engine="python")
    df.columns = [str(c).strip() for c in df.columns]
    return df


def guess_platform(headers: list[str]) -> str:
    n = {norm(h) for h in headers}
    if {"lineitemquantity", "lineitemsku", "handle", "variantsku", "variantinventoryqty"} & n:
        return "shopify"
    if {"saledate", "listingid", "transactionid", "dateshipped"} & n:
        return "etsy"
    if {"regularprice", "ordernumber", "orderstatus", "datecreated", "instock"} & n:
        return "woocommerce"
    return "csv"


# ---------------------------------------------------------------------------------------------
# importers
# ---------------------------------------------------------------------------------------------


def _cell(row: pd.Series, cols: dict[str, str], field: str, default=""):
    col = cols.get(field)
    if col is None:
        return default
    v = row.get(col, default)
    return default if v is None or (isinstance(v, float) and pd.isna(v)) else v


def _get_or_create_product(
    session: Session, cache: dict[str, Product], sku: str, name: str, price: float, platform: str
) -> tuple[Product, bool]:
    p = cache.get(sku)
    if p is not None:
        return p, False
    p = session.scalar(select(Product).where(Product.sku == sku))
    created = False
    if p is None:
        p = Product(sku=sku, name=name or sku, price=price, platform=platform)
        session.add(p)
        created = True
    cache[sku] = p
    return p, created


def import_orders(session: Session, df: pd.DataFrame, platform: str = "csv") -> ImportResult:
    cols = map_columns(list(df.columns), KIND_FIELDS["orders"])
    res = ImportResult("orders", platform)
    for need in ("order_id", "ordered_at", "quantity"):
        if need not in cols:
            raise ValueError(f"Orders file is missing a '{need}' column. Found columns: {list(df.columns)}")
    if "sku" not in cols and "name" not in cols:
        raise ValueError("Orders file needs a SKU or product name column for each line item.")

    existing = set(session.scalars(select(Order.external_id).where(Order.platform == platform)))
    products: dict[str, Product] = {}
    new_skus = 0

    df = df.copy()
    df["_oid"] = df[cols["order_id"]].astype(str).str.strip()
    for oid, group in df.groupby("_oid", sort=False):
        if not oid:
            res.skipped += len(group)
            continue
        if oid in existing:
            res.skipped += 1
            continue

        def first(field: str, _g=group):
            col = cols.get(field)
            if col is None:
                return ""
            vals = [v for v in _g[col].tolist() if str(v).strip() not in ("", "nan")]
            return vals[0] if vals else ""

        ordered_at = parse_datetime(first("ordered_at"))
        if ordered_at is None:
            res.skipped += 1
            res.warnings.append(f"Order {oid}: unreadable date, skipped")
            continue
        status = str(first("status") or "paid").strip().lower().removeprefix("wc-")
        if status in CANCELLED:
            res.skipped += 1
            continue

        order = Order(
            platform=platform,
            external_id=oid,
            ordered_at=ordered_at,
            status=status,
            discount=abs(parse_money(first("discount"))),
            shipping_charged=parse_money(first("shipping_charged")),
            shipping_cost=parse_money(first("shipping_cost")) if cols.get("shipping_cost") else None,
            tax=parse_money(first("tax")),
            refunded=abs(parse_money(first("refunded"))),
            fees=abs(parse_money(first("fees"))) if cols.get("fees") else None,
            currency=str(first("currency") or "USD").upper()[:10],
        )
        line_subtotal = 0.0
        for _, row in group.iterrows():
            qty = parse_int(_cell(row, cols, "quantity", 0))
            name = str(_cell(row, cols, "name", "")).strip()
            sku = str(_cell(row, cols, "sku", "")).strip()
            if qty <= 0 or (not sku and not name):
                continue
            if not sku:
                sku = "NOSKU-" + _slug(name)
            price = parse_money(_cell(row, cols, "unit_price", 0))
            cost = _cell(row, cols, "unit_cost", "")
            line = OrderLine(
                sku=sku,
                name=name,
                quantity=qty,
                unit_price=price,
                discount=abs(parse_money(_cell(row, cols, "line_discount", 0))),
                unit_cost=parse_money(cost) if str(cost).strip() else None,
            )
            order.lines.append(line)
            line_subtotal += qty * price
            _, created = _get_or_create_product(session, products, sku, name, price, platform)
            new_skus += int(created)
            res.lines += 1
        if not order.lines:
            res.skipped += 1
            continue
        sub = parse_money(first("subtotal"))
        order.subtotal = sub if sub > 0 else line_subtotal
        total = parse_money(first("total"))
        order.total = total if total > 0 else order.subtotal - order.discount + order.shipping_charged + order.tax
        if status in {"refunded"} and order.refunded == 0:
            order.refunded = order.total
        session.add(order)
        existing.add(oid)
        res.created += 1
    if new_skus:
        res.warnings.append(
            f"{new_skus} products were created from order lines — import your products file to add costs and stock levels."
        )
    if any(k.startswith("NOSKU-") for k in products):
        res.warnings.append("Some line items had no SKU; we created one from the product name.")
    return res


def import_products(session: Session, df: pd.DataFrame, platform: str = "csv") -> ImportResult:
    cols = map_columns(list(df.columns), KIND_FIELDS["products"])
    res = ImportResult("products", platform)
    if "sku" not in cols:
        raise ValueError(f"Products file needs a SKU column. Found columns: {list(df.columns)}")
    suppliers = {s.name.lower(): s for s in session.scalars(select(Supplier))}
    last_title = last_vendor = last_category = last_handle = ""
    seen: dict[str, Product] = {}
    for _, row in df.iterrows():
        handle = str(_cell(row, cols, "external_id", "")).strip()
        title = str(_cell(row, cols, "name", "")).strip()
        vendor = str(_cell(row, cols, "supplier", "")).strip()
        category = str(_cell(row, cols, "category", "")).strip()
        # Shopify only fills Title/Vendor/Type on a product's first variant row; later rows of the
        # same Handle are variants with blanks, so carry those values forward.
        continuation = not title and bool(handle) and handle == last_handle
        if not continuation:
            last_title, last_vendor, last_category = title, vendor, category
        else:
            last_vendor = vendor or last_vendor
            last_category = category or last_category
        last_handle = handle
        sku = str(_cell(row, cols, "sku", "")).strip()
        if not sku:
            res.skipped += 1
            continue
        option = str(_cell(row, cols, "option", "")).strip()
        name = title or last_title
        if option and option.lower() not in {"default title", "default"} and option not in name:
            name = f"{name} – {option}" if name else option
        p = seen.get(sku) or session.scalar(select(Product).where(Product.sku == sku))
        if p is None:
            p = Product(sku=sku, platform=platform)
            session.add(p)
            res.created += 1
        elif sku not in seen:
            res.updated += 1
        seen[sku] = p
        if name:
            p.name = name
        if last_category:
            p.category = last_category
        if cols.get("price") and str(_cell(row, cols, "price", "")).strip():
            p.price = parse_money(_cell(row, cols, "price"))
        if cols.get("cost") and str(_cell(row, cols, "cost", "")).strip():
            p.cost = parse_money(_cell(row, cols, "cost"))
        if cols.get("on_hand") and str(_cell(row, cols, "on_hand", "")).strip():
            p.on_hand = max(parse_int(_cell(row, cols, "on_hand")), 0)
        if cols.get("on_order") and str(_cell(row, cols, "on_order", "")).strip():
            p.on_order = max(parse_int(_cell(row, cols, "on_order")), 0)
        if cols.get("lead_time_days") and str(_cell(row, cols, "lead_time_days", "")).strip():
            p.lead_time_days = parse_int(_cell(row, cols, "lead_time_days"))
        if cols.get("moq") and str(_cell(row, cols, "moq", "")).strip():
            p.moq = parse_int(_cell(row, cols, "moq"))
        if cols.get("external_id"):
            p.external_id = str(_cell(row, cols, "external_id", ""))[:100]
        sup_name = last_vendor
        if sup_name:
            sup = suppliers.get(sup_name.lower())
            if sup is None:
                sup = Supplier(name=sup_name)
                session.add(sup)
                suppliers[sup_name.lower()] = sup
            p.supplier = sup
        status = str(_cell(row, cols, "status", "")).strip().lower()
        if status in {"archived", "draft", "false", "private"}:
            p.active = False
    return res


def import_inventory(session: Session, df: pd.DataFrame, platform: str = "csv") -> ImportResult:
    """Stock levels. Multiple locations are summed per SKU."""
    cols = map_columns(list(df.columns), KIND_FIELDS["inventory"])
    res = ImportResult("inventory", platform)
    if "sku" not in cols or "on_hand" not in cols:
        raise ValueError(f"Inventory file needs SKU and on-hand columns. Found: {list(df.columns)}")
    totals: dict[str, list[int]] = {}
    for _, row in df.iterrows():
        sku = str(_cell(row, cols, "sku", "")).strip()
        if not sku:
            res.skipped += 1
            continue
        t = totals.setdefault(sku, [0, 0])
        t[0] += parse_int(_cell(row, cols, "on_hand", 0))
        t[1] += parse_int(_cell(row, cols, "on_order", 0))
    for sku, (on_hand, on_order) in totals.items():
        p = session.scalar(select(Product).where(Product.sku == sku))
        if p is None:
            p = Product(sku=sku, name=sku, platform=platform)
            session.add(p)
            res.created += 1
        else:
            res.updated += 1
        p.on_hand = max(on_hand, 0)
        if cols.get("on_order"):
            p.on_order = max(on_order, 0)
    return res


def import_suppliers(session: Session, df: pd.DataFrame, platform: str = "csv") -> ImportResult:
    cols = map_columns(list(df.columns), KIND_FIELDS["suppliers"])
    res = ImportResult("suppliers", platform)
    if "name" not in cols:
        raise ValueError(f"Suppliers file needs a supplier name column. Found: {list(df.columns)}")
    for _, row in df.iterrows():
        name = str(_cell(row, cols, "name", "")).strip()
        if not name:
            res.skipped += 1
            continue
        s = session.scalar(select(Supplier).where(Supplier.name == name))
        if s is None:
            s = Supplier(name=name)
            session.add(s)
            res.created += 1
        else:
            res.updated += 1
        for f in ("email", "contact_name", "notes"):
            v = str(_cell(row, cols, f, "")).strip()
            if v:
                setattr(s, f, v)
        for f in ("lead_time_days", "moq", "case_pack"):
            v = str(_cell(row, cols, f, "")).strip()
            if v:
                setattr(s, f, max(parse_int(v), 0 if f == "lead_time_days" else 1))
        for f in ("lead_time_std_days", "min_order_value"):
            v = str(_cell(row, cols, f, "")).strip()
            if v:
                setattr(s, f, max(parse_money(v), 0.0))
        skus = str(_cell(row, cols, "skus", "")).strip()
        if skus:
            session.flush()
            for sku in re.split(r"[;,|\s]+", skus):
                p = session.scalar(select(Product).where(Product.sku == sku)) if sku else None
                if p is not None:
                    p.supplier = s
    return res


def import_ad_spend(session: Session, df: pd.DataFrame, platform: str = "csv") -> ImportResult:
    cols = map_columns(list(df.columns), KIND_FIELDS["ad_spend"])
    res = ImportResult("ad_spend", platform)
    if "day" not in cols or "amount" not in cols:
        raise ValueError(f"Ad spend file needs Date and Amount/Spend columns. Found: {list(df.columns)}")
    existing = {(a.day, a.channel, a.sku) for a in session.scalars(select(AdSpend))}
    for _, row in df.iterrows():
        dt = parse_datetime(_cell(row, cols, "day", ""))
        amount = parse_money(_cell(row, cols, "amount", 0))
        if dt is None or amount == 0:
            res.skipped += 1
            continue
        channel = str(_cell(row, cols, "channel", "") or "other").strip() or "other"
        sku = str(_cell(row, cols, "sku", "")).strip() or None
        key = (dt.date(), channel, sku)
        if key in existing:
            res.skipped += 1
            continue
        session.add(AdSpend(day=dt.date(), channel=channel, sku=sku, amount=amount))
        existing.add(key)
        res.created += 1
    return res


IMPORTERS = {
    "orders": import_orders,
    "products": import_products,
    "inventory": import_inventory,
    "suppliers": import_suppliers,
    "ad_spend": import_ad_spend,
}


def import_file(
    session: Session,
    source: str | Path | bytes | BinaryIO,
    kind: str | None = None,
    platform: str | None = None,
    filename: str = "",
) -> ImportResult:
    """Detect the export type and import it. Commits are left to the caller."""
    df = read_table(source)
    if df.empty:
        raise ValueError("The file is empty.")
    kind = kind or detect_kind(list(df.columns))
    if kind not in IMPORTERS:
        raise ValueError(
            "Couldn't tell what this file is. Choose the type (orders, products, inventory, suppliers, "
            f"ad_spend). Columns found: {list(df.columns)[:15]}"
        )
    platform = platform or guess_platform(list(df.columns))
    result = IMPORTERS[kind](session, df, platform)
    if not filename and isinstance(source, (str, Path)):
        filename = Path(source).name
    session.add(ImportLog(source=platform, kind=kind, filename=filename[:300], stats=result.as_dict()))
    session.flush()
    return result


__all__ = [
    "ImportResult",
    "import_ad_spend",
    "import_file",
    "import_inventory",
    "import_orders",
    "import_products",
    "import_suppliers",
    "parse_datetime",
    "parse_money",
    "read_table",
]
