"""Column aliases for Shopify, WooCommerce, Etsy and generic CSV exports.

Headers are normalised (lower-case, non-alphanumerics removed) before matching, so
"Lineitem SKU", "lineitem_sku" and "LINEITEM-SKU" are all the same.
"""

from __future__ import annotations

import re


def norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(header).lower())


ORDER_FIELDS: dict[str, list[str]] = {
    "order_id": ["Name", "Order ID", "Order Number", "Order #", "order_id", "Order", "Order No"],
    "ordered_at": ["Created at", "Order Date", "Sale Date", "Date", "Paid at", "Date Paid", "date_created", "Order Created"],
    "status": ["Financial Status", "Order Status", "Status"],
    "sku": ["Lineitem sku", "SKU", "Item SKU", "Product SKU", "Variant SKU", "Line Item SKU"],
    "name": ["Lineitem name", "Item Name", "Product Name", "Item", "Product", "Title", "Line Item Name"],
    "quantity": ["Lineitem quantity", "Quantity", "Qty", "Item Quantity", "Line Item Quantity"],
    "unit_price": ["Lineitem price", "Price", "Item Price", "Item Cost", "Unit Price", "Line Item Price"],
    "line_discount": ["Lineitem discount", "Item Discount", "Line Discount"],
    "unit_cost": ["Cost per item", "Unit Cost", "COGS", "Item COGS", "Cost of Goods"],
    "subtotal": ["Subtotal", "Order Subtotal", "Order Value", "Order Subtotal Amount"],
    "discount": ["Discount Amount", "Order Discount", "Cart Discount", "Discount", "Discount Total"],
    "shipping_charged": ["Shipping", "Order Shipping", "Shipping Total", "Order Shipping Amount", "Shipping Charged"],
    "shipping_cost": ["Shipping Label Cost", "Postage Cost", "Shipping Cost", "Label Cost"],
    "tax": ["Taxes", "Tax", "Order Sales Tax", "Tax Total", "Order Total Tax Amount", "Sales Tax"],
    "total": ["Total", "Order Total", "Order Net", "Order Total Amount"],
    "refunded": ["Refunded Amount", "Refund", "Refunds", "Order Refund Amount"],
    "fees": ["Fees", "Transaction Fees", "Payment Fees", "Processing Fees", "Card Processing Fees"],
    "currency": ["Currency", "Order Currency"],
}

PRODUCT_FIELDS: dict[str, list[str]] = {
    "sku": ["Variant SKU", "SKU", "Item SKU", "Product SKU"],
    "name": ["Title", "Name", "Product Name", "Item Name", "Product"],
    "option": ["Option1 Value", "Variant", "Variation", "Variations"],
    "category": ["Type", "Product Type", "Category", "Categories", "Product Category"],
    "price": ["Variant Price", "Price", "Regular price", "Regular Price", "Sale price"],
    "cost": ["Cost per item", "Cost", "Unit Cost", "COGS", "Cost Price"],
    "on_hand": [
        "Variant Inventory Qty",
        "Inventory Qty",
        "Stock",
        "Quantity",
        "On hand",
        "Available",
        "Stock Quantity",
        "Inventory",
        "In stock?",
    ],
    "on_order": ["On Order", "Incoming", "Incoming Qty"],
    "supplier": ["Vendor", "Supplier", "Supplier Name"],
    "lead_time_days": ["Lead Time Days", "Lead Time", "Lead time (days)"],
    "moq": ["MOQ", "Min Order Qty", "Minimum Order Quantity"],
    "external_id": ["Handle", "ID", "Product ID", "Listing ID"],
    "status": ["Status", "Published", "Variant Inventory Policy"],
}

INVENTORY_FIELDS: dict[str, list[str]] = {
    "sku": ["SKU", "Variant SKU", "Item SKU"],
    "on_hand": ["On hand", "On hand (current)", "Available", "Quantity", "Stock", "Inventory Qty", "Available (not editable)"],
    "on_order": ["Incoming", "Incoming (not editable)", "On Order"],
    "location": ["Location"],
}

SUPPLIER_FIELDS: dict[str, list[str]] = {
    "name": ["Supplier", "Name", "Supplier Name", "Vendor"],
    "email": ["Email", "Supplier Email", "Contact Email"],
    "contact_name": ["Contact", "Contact Name"],
    "lead_time_days": ["Lead Time Days", "Lead Time", "Lead time (days)"],
    "lead_time_std_days": ["Lead Time Std Days", "Lead Time Variability", "Lead Time Std"],
    "moq": ["MOQ", "Min Order Qty", "Minimum Order Quantity"],
    "case_pack": ["Case Pack", "Pack Size", "Order Multiple"],
    "min_order_value": ["Min Order Value", "Minimum Order Value"],
    "notes": ["Notes"],
    "skus": ["SKUs", "Products"],
}

AD_FIELDS: dict[str, list[str]] = {
    "day": ["Date", "Day", "Reporting starts"],
    "channel": ["Channel", "Platform", "Source"],
    "sku": ["SKU", "Product SKU"],
    "amount": ["Amount", "Spend", "Amount spent (USD)", "Cost", "Ad Spend"],
}

KIND_FIELDS = {
    "orders": ORDER_FIELDS,
    "products": PRODUCT_FIELDS,
    "inventory": INVENTORY_FIELDS,
    "suppliers": SUPPLIER_FIELDS,
    "ad_spend": AD_FIELDS,
}


def map_columns(headers: list[str], fields: dict[str, list[str]]) -> dict[str, str]:
    """Return {canonical_field: actual_header} for headers we recognise."""
    by_norm = {norm(h): h for h in headers}
    out: dict[str, str] = {}
    for field, aliases in fields.items():
        for alias in aliases:
            h = by_norm.get(norm(alias))
            if h is not None and h not in out.values():
                out[field] = h
                break
    return out


def detect_kind(headers: list[str]) -> str:
    """Guess what a CSV export contains from its headers."""
    n = {norm(h) for h in headers}

    def has(*names: str) -> bool:
        return any(norm(x) in n for x in names)

    if has("Lineitem quantity", "Lineitem sku") or (
        has("Order ID", "Order Number", "Name", "Order")
        and has("Quantity", "Qty")
        and has("Created at", "Order Date", "Sale Date", "Date Paid", "Date")
    ):
        return "orders"
    if has("Supplier", "Supplier Name") and has("Lead Time Days", "Lead Time", "Email") and not has("SKU", "Variant SKU"):
        return "suppliers"
    if has("Spend", "Amount spent (USD)", "Ad Spend") or (has("Channel") and has("Amount")):
        return "ad_spend"
    if has("Handle", "Variant SKU", "Variant Price", "Regular price", "Price"):
        return "products"
    if has("SKU") and has("On hand", "Available", "Incoming", "Quantity", "Stock"):
        return "inventory"
    if has("Supplier", "Supplier Name", "Name") and has("Lead Time Days", "Lead Time", "MOQ"):
        return "suppliers"
    return "unknown"
