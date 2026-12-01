from __future__ import annotations

from sqlalchemy import select

from shopstock.analytics import profit_report
from shopstock.engine.alerts import alerts_frame, build_alerts
from shopstock.models import Product, PurchaseOrder
from shopstock.planner import build_plan, effective_settings
from shopstock.purchase_orders import (
    cancel,
    draft_purchase_orders,
    mark_received,
    mark_sent,
    po_email,
    po_pdf,
    po_total,
    send_email,
)

from .conftest import AS_OF


def test_demo_alerts_cover_every_kind(demo_session):
    plan = build_plan(demo_session, as_of=AS_OF)
    prof = profit_report(demo_session, end=AS_OF, days=90, compare=False)
    alerts = build_alerts(plan.table, prof.by_product)
    kinds = {a.kind for a in alerts}
    assert {"stockout", "stockout_risk", "overstock", "dead_stock", "losing_money"} <= kinds
    assert alerts[0].severity == "critical"
    by = {(a.kind, a.sku): a for a in alerts}
    assert ("stockout", "PP-C-CIN-8") in by
    assert ("dead_stock", "PP-C-PAT-8") in by
    assert ("losing_money", "PP-G-SPA") in by  # over-advertised gift set
    assert by[("dead_stock", "PP-C-PAT-8")].money_at_stake == 140 * 7.40
    df = alerts_frame(alerts)
    assert list(df.columns)[:3] == ["severity", "kind", "sku"]


def test_alerts_empty_plan():
    import pandas as pd

    assert build_alerts(pd.DataFrame()) == []


def test_slow_mover_alert():
    import pandas as pd

    plan = pd.DataFrame(
        [
            dict(
                sku="S",
                name="Slow",
                status="ok",
                on_hand=100,
                avg_daily_demand=0.2,
                lead_time_days=7,
                price=10,
                cost=4,
                days_of_cover=90,
                units_sold_90=10,
                days_since_last_sale=5,
                stockout_in_days=None,
                order_qty=0,
                supplier="",
            )
        ]
    )
    alerts = build_alerts(plan)
    assert [a.kind for a in alerts] == ["slow_mover"]


def test_draft_pos_grouped_by_supplier(demo_session):
    plan = build_plan(demo_session, as_of=AS_OF)
    res = draft_purchase_orders(demo_session, plan)
    assert len(res.created) == 3
    assert len({po.supplier_id for po in res.created}) == 3
    po = res.created[0]
    assert po.status == "draft" and po.number.startswith("PO-")
    assert po.number != "PO-1001"  # demo already has PO-1001
    # drafting again replaces drafts instead of piling up
    again = draft_purchase_orders(demo_session, plan)
    drafts = demo_session.scalars(select(PurchaseOrder).where(PurchaseOrder.status == "draft")).all()
    assert len(drafts) == len(again.created)


def test_po_pdf_and_email(demo_session):
    plan = build_plan(demo_session, as_of=AS_OF)
    po = draft_purchase_orders(demo_session, plan).created[0]
    st = effective_settings(demo_session)
    pdf = po_pdf(po, st)
    assert pdf.startswith(b"%PDF") and len(pdf) > 1500
    subject, body = po_email(po, st)
    assert po.number in subject
    assert f"${po_total(po):,.2f}" in body
    assert all(line.sku in body for line in po.lines)


def test_po_lifecycle_updates_stock(demo_session):
    plan = build_plan(demo_session, as_of=AS_OF)
    po = draft_purchase_orders(demo_session, plan, skus=["PP-C-CIN-8"]).created[0]
    p = demo_session.scalar(select(Product).where(Product.sku == "PP-C-CIN-8"))
    qty = po.lines[0].quantity
    on_order_before = p.on_order
    mark_sent(demo_session, po)
    assert p.on_order == on_order_before + qty and po.status == "sent"
    mark_received(demo_session, po)
    assert p.on_hand == qty and p.on_order == on_order_before and po.status == "received"


def test_cancel_sent_po(demo_session):
    plan = build_plan(demo_session, as_of=AS_OF)
    po = draft_purchase_orders(demo_session, plan, skus=["PP-C-BAL-8"]).created[0]
    p = demo_session.scalar(select(Product).where(Product.sku == "PP-C-BAL-8"))
    before = p.on_order
    mark_sent(demo_session, po)
    cancel(demo_session, po)
    assert p.on_order == before and po.status == "cancelled"


def test_min_order_value_warning(demo_session):
    plan = build_plan(demo_session, as_of=AS_OF)
    res = draft_purchase_orders(demo_session, plan, skus=["PP-C-MINI"])  # Pacific: $1,500 minimum
    assert any("minimum" in w for w in res.warnings)


def test_send_email_requires_smtp(demo_session):
    import pytest

    st = effective_settings(demo_session)
    st.smtp_host = ""
    with pytest.raises(RuntimeError, match="Email isn't set up"):
        send_email(st, "x@example.com", "s", "b")
