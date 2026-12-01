"""Draft purchase orders from the reorder plan, PDF + email text, and receiving stock."""

from __future__ import annotations

import io
import smtplib
from dataclasses import dataclass
from datetime import date, timedelta
from email.message import EmailMessage

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import Settings
from .models import Product, PurchaseOrder, PurchaseOrderLine, Supplier
from .planner import PlanResult, effective_settings, reorder_list


@dataclass
class DraftResult:
    created: list[PurchaseOrder]
    unassigned: list[str]  # SKUs to reorder that have no supplier
    warnings: list[str]


def next_po_number(session: Session) -> str:
    nums = session.scalars(select(PurchaseOrder.number)).all()
    best = 1000
    for n in nums:
        try:
            best = max(best, int(str(n).rsplit("-", 1)[-1]))
        except ValueError:
            continue
    return f"PO-{best + 1}"


def draft_purchase_orders(
    session: Session, plan: PlanResult, skus: list[str] | None = None, replace_drafts: bool = True
) -> DraftResult:
    """Create one draft PO per supplier for everything the plan says to reorder."""
    todo = reorder_list(plan)
    if skus is not None:
        todo = todo[todo["sku"].isin(skus)]
    if replace_drafts:
        for po in session.scalars(select(PurchaseOrder).where(PurchaseOrder.status == "draft")):
            session.delete(po)
        session.flush()
    created, unassigned, warnings = [], [], []
    for supplier_id, group in todo.groupby(todo["supplier_id"].fillna(-1)):
        if supplier_id == -1:
            unassigned.extend(group["sku"].tolist())
            continue
        sup = session.get(Supplier, int(supplier_id))
        po = PurchaseOrder(
            number=next_po_number(session),
            supplier_id=sup.id,
            status="draft",
            expected_at=plan.as_of + timedelta(days=sup.lead_time_days),
        )
        for _, r in group.iterrows():
            po.lines.append(
                PurchaseOrderLine(sku=r["sku"], name=r["name"], quantity=int(r["order_qty"]), unit_cost=float(r["cost"] or 0.0))
            )
        session.add(po)
        session.flush()
        total = po_total(po)
        if sup.min_order_value and total < sup.min_order_value:
            warnings.append(
                f"{po.number} ({sup.name}) is ${total:,.2f}, below their ${sup.min_order_value:,.0f} "
                "minimum order — add items or wait."
            )
        created.append(po)
    if unassigned:
        warnings.append(f"{len(unassigned)} products to reorder have no supplier: {', '.join(unassigned[:8])}")
    return DraftResult(created, unassigned, warnings)


def po_total(po: PurchaseOrder) -> float:
    return round(sum(line.quantity * line.unit_cost for line in po.lines), 2)


def po_email(po: PurchaseOrder, settings: Settings) -> tuple[str, str]:
    """Plain-text email to the supplier. Returns (subject, body)."""
    sup = po.supplier
    greeting = f"Hi {sup.contact_name.split()[0]}," if sup.contact_name else "Hello,"
    rows = "\n".join(f"  - {line.sku}  {line.name}: {line.quantity} units @ ${line.unit_cost:,.2f}" for line in po.lines)
    total_units = sum(line.quantity for line in po.lines)
    body = (
        f"{greeting}\n\n"
        f"Please find our purchase order {po.number} below (PDF attached).\n\n"
        f"{rows}\n\n"
        f"Total: {total_units} units, ${po_total(po):,.2f}\n"
        + (f"Requested delivery: {po.expected_at:%B %d, %Y}\n" if po.expected_at else "")
        + "\nCould you confirm availability and the expected ship date?\n\n"
        f"Thank you,\n{settings.store_name}\n"
    )
    return f"Purchase order {po.number} from {settings.store_name}", body


def po_pdf(po: PurchaseOrder, settings: Settings) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=LETTER,
        leftMargin=0.8 * inch,
        rightMargin=0.8 * inch,
        topMargin=0.8 * inch,
        bottomMargin=0.8 * inch,
        title=po.number,
    )
    st = getSampleStyleSheet()
    sup = po.supplier
    created = po.created_at.date() if po.created_at else date.today()
    story = [
        Paragraph(f"<b>{settings.store_name}</b>", st["Title"]),
        Paragraph(f"Purchase Order <b>{po.number}</b>", st["Heading2"]),
        Spacer(1, 6),
        Table(
            [
                ["Supplier", sup.name, "Date", f"{created:%b %d, %Y}"],
                ["Contact", sup.contact_name or "-", "Deliver by", f"{po.expected_at:%b %d, %Y}" if po.expected_at else "-"],
                ["Email", sup.email or "-", "Status", po.status.title()],
            ],
            colWidths=[0.9 * inch, 2.6 * inch, 0.9 * inch, 1.6 * inch],
            style=TableStyle(
                [
                    ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                    ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 10),
                ]
            ),
        ),
        Spacer(1, 16),
    ]
    data = [["SKU", "Product", "Qty", "Unit cost", "Line total"]]
    for line in po.lines:
        data.append(
            [
                line.sku,
                Paragraph(line.name, st["BodyText"]),
                f"{line.quantity:,}",
                f"${line.unit_cost:,.2f}",
                f"${line.quantity * line.unit_cost:,.2f}",
            ]
        )
    data.append(["", "Total", f"{sum(line.quantity for line in po.lines):,}", "", f"${po_total(po):,.2f}"])
    t = Table(data, colWidths=[1.2 * inch, 2.9 * inch, 0.6 * inch, 0.9 * inch, 1.0 * inch], repeatRows=1)
    t.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f3a5f")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
                ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.grey),
                ("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.black),
                ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#f3f6fa")]),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story += [t, Spacer(1, 18)]
    if po.notes:
        story.append(Paragraph(f"<b>Notes:</b> {po.notes}", st["BodyText"]))
    story.append(Paragraph("Please confirm this order and the expected ship date by email.", st["BodyText"]))
    doc.build(story)
    return buf.getvalue()


def mark_sent(session: Session, po: PurchaseOrder) -> None:
    """Supplier has the order: units count as 'on order' from now on."""
    if po.status != "draft":
        return
    for line in po.lines:
        p = session.scalar(select(Product).where(Product.sku == line.sku))
        if p:
            p.on_order = (p.on_order or 0) + line.quantity
    po.status = "sent"


def mark_received(session: Session, po: PurchaseOrder, received: dict[str, int] | None = None) -> None:
    """Goods arrived: move units from on-order to on-hand (optionally partial quantities)."""
    if po.status not in ("sent", "draft"):
        return
    was_sent = po.status == "sent"
    for line in po.lines:
        qty = int(received.get(line.sku, line.quantity)) if received else line.quantity
        p = session.scalar(select(Product).where(Product.sku == line.sku))
        if p:
            p.on_hand = (p.on_hand or 0) + qty
            if was_sent:
                p.on_order = max((p.on_order or 0) - line.quantity, 0)
            if line.unit_cost:
                p.cost = line.unit_cost
    po.status = "received"


def cancel(session: Session, po: PurchaseOrder) -> None:
    if po.status == "sent":
        for line in po.lines:
            p = session.scalar(select(Product).where(Product.sku == line.sku))
            if p:
                p.on_order = max((p.on_order or 0) - line.quantity, 0)
    po.status = "cancelled"


def email_configured(settings: Settings) -> bool:
    return bool(settings.smtp_host and settings.smtp_from)


def send_email(
    settings: Settings, to: str, subject: str, body: str, attachments: list[tuple[str, bytes, str]] | None = None
) -> None:
    """Send via SMTP (STARTTLS). attachments: (filename, data, mime 'type/subtype')."""
    if not email_configured(settings):
        raise RuntimeError("Email isn't set up. Add SMTP_HOST, SMTP_FROM (and login) to your .env file.")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = settings.smtp_from, to, subject
    msg.set_content(body)
    for name, data, mime in attachments or []:
        maintype, subtype = mime.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
        smtp.starttls()
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(msg)


def send_po(session: Session, po: PurchaseOrder) -> None:
    s = effective_settings(session)
    if not po.supplier.email:
        raise RuntimeError(f"{po.supplier.name} has no email address.")
    subject, body = po_email(po, s)
    send_email(s, po.supplier.email, subject, body, [(f"{po.number}.pdf", po_pdf(po, s), "application/pdf")])
    mark_sent(session, po)


def open_po_value(session: Session) -> float:
    q = (
        select(func.sum(PurchaseOrderLine.quantity * PurchaseOrderLine.unit_cost))
        .join(PurchaseOrder)
        .where(PurchaseOrder.status == "sent")
    )
    return float(session.scalar(q) or 0.0)
