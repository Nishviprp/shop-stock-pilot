"""REST API (FastAPI). Run: ``uvicorn shopstock.api:app`` → docs at http://localhost:8000/docs

Set ``SSP_API_KEY`` to require an ``X-API-Key`` header on every /api route.
"""

from __future__ import annotations

import math
import os
from collections.abc import Iterator
from datetime import date

import pandas as pd
from fastapi import Depends, FastAPI, File, Form, HTTPException, Security, UploadFile
from fastapi.responses import Response
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import __version__
from .analytics import daily_kpis, pct_change, profit_report
from .db import session_factory, set_setting
from .engine.alerts import build_alerts
from .inventory_kpis import inventory_kpis
from .models import Product, PurchaseOrder, Supplier
from .planner import POLICY_KEYS, build_plan, effective_settings, reorder_list

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_key(key: str | None = Security(api_key_header)) -> None:
    expected = os.environ.get("SSP_API_KEY", "").strip()
    if expected and key != expected:
        raise HTTPException(401, "Missing or wrong X-API-Key header")


def get_db() -> Iterator[Session]:
    s = session_factory()()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


app = FastAPI(
    title="shop-stock-pilot API",
    version=__version__,
    description="Inventory forecasting, reorder planning and true profit for small online stores.",
)


def records(df: pd.DataFrame) -> list[dict]:
    """DataFrame -> JSON-safe records (NaN/None -> null, dates -> ISO)."""
    if df is None or df.empty:
        return []
    out = []
    for row in df.to_dict(orient="records"):
        clean = {}
        for k, v in row.items():
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                v = None
            elif isinstance(v, (pd.Timestamp, date)):
                v = v.isoformat()[:10]
            elif hasattr(v, "item"):
                v = v.item()
            clean[k] = v
        out.append(clean)
    return out


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


router_deps = [Depends(require_key)]


@app.get("/api/summary", dependencies=router_deps)
def summary(days: int = 30, db: Session = Depends(get_db)):
    rep = profit_report(db, days=days)
    plan = build_plan(db)
    st = effective_settings(db)
    inv = inventory_kpis(plan.table, st.overstock_days, st.dead_stock_days)
    changes = {k: pct_change(v, (rep.previous or {}).get(k)) for k, v in rep.summary.items() if isinstance(v, (int, float))}
    return {
        "store": st.store_name,
        "currency": st.currency,
        "as_of": plan.as_of.isoformat(),
        "period": {"start": rep.start.isoformat(), "end": rep.end.isoformat()},
        "sales": rep.summary,
        "previous": rep.previous,
        "change_pct": changes,
        "inventory": inv,
    }


@app.get("/api/plan", dependencies=router_deps)
def plan(only_reorder: bool = False, db: Session = Depends(get_db)):
    p = build_plan(db)
    return {"as_of": p.as_of.isoformat(), "items": records(reorder_list(p) if only_reorder else p.table)}


@app.get("/api/alerts", dependencies=router_deps)
def alerts(db: Session = Depends(get_db)):
    st = effective_settings(db)
    p = build_plan(db)
    prof = profit_report(db, days=90, compare=False)
    return [a.to_dict() for a in build_alerts(p.table, prof.by_product, st.overstock_days, st.dead_stock_days)]


@app.get("/api/profit", dependencies=router_deps)
def profit(days: int = 30, start: date | None = None, end: date | None = None, db: Session = Depends(get_db)):
    rep = profit_report(db, start=start, end=end, days=days)
    return {
        "start": rep.start.isoformat(),
        "end": rep.end.isoformat(),
        "summary": rep.summary,
        "previous": rep.previous,
        "products": records(rep.by_product),
        "daily": records(daily_kpis(rep)),
    }


@app.get("/api/forecast/{sku}", dependencies=router_deps)
def forecast(sku: str, horizon: int = 90, history_days: int = 365, db: Session = Depends(get_db)):
    p = build_plan(db, horizon=max(horizon, 30))
    if sku not in p.forecasts:
        raise HTTPException(404, f"Unknown or inactive SKU {sku}")
    fc, hist = p.forecasts[sku], p.history[sku].iloc[-history_days:]
    return {
        "sku": sku,
        "method": fc.method,
        "notes": fc.notes,
        "sigma_daily": round(fc.sigma_daily, 3),
        "history": [{"date": d.date().isoformat(), "units": float(v)} for d, v in hist.items()],
        "forecast": [{"date": d.date().isoformat(), "units": round(float(v), 3)} for d, v in fc.series().iloc[:horizon].items()],
    }


@app.get("/api/products", dependencies=router_deps)
def products(db: Session = Depends(get_db)):
    rows = db.scalars(select(Product).order_by(Product.sku)).all()
    return [
        dict(
            sku=p.sku,
            name=p.name,
            category=p.category,
            price=p.price,
            cost=p.cost,
            on_hand=p.on_hand,
            on_order=p.on_order,
            supplier=p.supplier.name if p.supplier else None,
            active=p.active,
        )
        for p in rows
    ]


class ProductPatch(BaseModel):
    cost: float | None = Field(None, ge=0)
    price: float | None = Field(None, ge=0)
    on_hand: int | None = Field(None, ge=0)
    supplier: str | None = None
    lead_time_days: int | None = Field(None, ge=0)
    moq: int | None = Field(None, ge=1)
    active: bool | None = None


@app.patch("/api/products/{sku}", dependencies=router_deps)
def update_product(sku: str, body: ProductPatch, db: Session = Depends(get_db)):
    p = db.scalar(select(Product).where(Product.sku == sku))
    if p is None:
        raise HTTPException(404, "Unknown SKU")
    data = body.model_dump(exclude_unset=True)
    if "supplier" in data:
        name = data.pop("supplier")
        p.supplier = db.scalar(select(Supplier).where(Supplier.name == name)) if name else None
        if name and p.supplier is None:
            raise HTTPException(404, f"Unknown supplier {name}")
    for k, v in data.items():
        setattr(p, k, v)
    return {"ok": True}


class SupplierIn(BaseModel):
    name: str
    email: str = ""
    contact_name: str = ""
    lead_time_days: int = Field(14, ge=0)
    lead_time_std_days: float = Field(0, ge=0)
    moq: int = Field(1, ge=1)
    case_pack: int = Field(1, ge=1)
    min_order_value: float = Field(0, ge=0)
    notes: str = ""


@app.get("/api/suppliers", dependencies=router_deps)
def suppliers(db: Session = Depends(get_db)):
    return [
        SupplierIn.model_validate(s, from_attributes=True).model_dump() | {"id": s.id}
        for s in db.scalars(select(Supplier).order_by(Supplier.name))
    ]


@app.put("/api/suppliers", dependencies=router_deps)
def upsert_supplier(body: SupplierIn, db: Session = Depends(get_db)):
    s = db.scalar(select(Supplier).where(Supplier.name == body.name)) or Supplier(name=body.name)
    for k, v in body.model_dump().items():
        setattr(s, k, v)
    db.add(s)
    db.flush()
    return {"id": s.id}


@app.post("/api/import", dependencies=router_deps)
async def import_csv(
    file: UploadFile = File(...), kind: str | None = Form(None), platform: str | None = Form(None), db: Session = Depends(get_db)
):
    from .importers import import_file

    data = await file.read()
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(413, "File too large (50 MB max)")
    try:
        res = import_file(db, data, kind=kind or None, platform=platform or None, filename=file.filename or "")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return res.as_dict()


@app.post("/api/sync/{platform}", dependencies=router_deps)
def sync(platform: str, since: date | None = None, db: Session = Depends(get_db)):
    from .connectors import ShopifyError, WooError, sync_shopify, sync_woocommerce

    fns = {"shopify": sync_shopify, "woocommerce": sync_woocommerce}
    if platform not in fns:
        raise HTTPException(404, "platform must be shopify or woocommerce")
    try:
        return [r.as_dict() for r in fns[platform](db, effective_settings(db), since=since)]
    except (ShopifyError, WooError) as e:
        raise HTTPException(400, str(e)) from e


def _po_dict(po: PurchaseOrder) -> dict:
    from .purchase_orders import po_total

    return {
        "id": po.id,
        "number": po.number,
        "supplier": po.supplier.name,
        "status": po.status,
        "expected_at": po.expected_at.isoformat() if po.expected_at else None,
        "total": po_total(po),
        "lines": [{"sku": ln.sku, "name": ln.name, "quantity": ln.quantity, "unit_cost": ln.unit_cost} for ln in po.lines],
    }


@app.get("/api/purchase-orders", dependencies=router_deps)
def list_pos(status: str | None = None, db: Session = Depends(get_db)):
    q = select(PurchaseOrder).order_by(PurchaseOrder.id.desc())
    if status:
        q = q.where(PurchaseOrder.status == status)
    return [_po_dict(po) for po in db.scalars(q)]


@app.post("/api/purchase-orders/draft", dependencies=router_deps)
def draft_pos(db: Session = Depends(get_db)):
    from .purchase_orders import draft_purchase_orders

    res = draft_purchase_orders(db, build_plan(db))
    return {"created": [_po_dict(po) for po in res.created], "warnings": res.warnings}


def _po(db: Session, po_id: int) -> PurchaseOrder:
    po = db.get(PurchaseOrder, po_id)
    if po is None:
        raise HTTPException(404, "Unknown purchase order")
    return po


@app.get("/api/purchase-orders/{po_id}/pdf", dependencies=router_deps)
def po_pdf_route(po_id: int, db: Session = Depends(get_db)):
    from .purchase_orders import po_pdf

    po = _po(db, po_id)
    return Response(
        po_pdf(po, effective_settings(db)),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{po.number}.pdf"'},
    )


@app.get("/api/purchase-orders/{po_id}/email", dependencies=router_deps)
def po_email_route(po_id: int, db: Session = Depends(get_db)):
    from .purchase_orders import po_email

    po = _po(db, po_id)
    subject, body = po_email(po, effective_settings(db))
    return {"to": po.supplier.email, "subject": subject, "body": body}


@app.post("/api/purchase-orders/{po_id}/{action}", dependencies=router_deps)
def po_action(po_id: int, action: str, db: Session = Depends(get_db)):
    from . import purchase_orders as pos

    po = _po(db, po_id)
    actions = {"mark-sent": pos.mark_sent, "received": pos.mark_received, "cancel": pos.cancel, "send": pos.send_po}
    if action not in actions:
        raise HTTPException(404, f"action must be one of {sorted(actions)}")
    try:
        actions[action](db, po)
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from e
    return _po_dict(po)


@app.get("/api/settings", dependencies=router_deps)
def get_settings_route(db: Session = Depends(get_db)):
    st = effective_settings(db)
    return {k: getattr(st, k) for k in POLICY_KEYS}


@app.put("/api/settings", dependencies=router_deps)
def put_settings(body: dict, db: Session = Depends(get_db)):
    unknown = set(body) - set(POLICY_KEYS)
    if unknown:
        raise HTTPException(400, f"Unknown settings: {sorted(unknown)}")
    for k, v in body.items():
        try:
            POLICY_KEYS[k](v)
        except (TypeError, ValueError) as e:
            raise HTTPException(400, f"Bad value for {k}") from e
        set_setting(db, k, str(v))
    return get_settings_route(db)


class AskIn(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    history: list[dict] = Field(default_factory=list)


@app.post("/api/ask", dependencies=router_deps)
def ask_route(body: AskIn, db: Session = Depends(get_db)):
    from .ai import ask

    history = [
        {"role": h.get("role"), "content": str(h.get("content", ""))[:4000]}
        for h in body.history
        if h.get("role") in ("user", "assistant")
    ]
    a = ask(db, body.question, history)
    return {
        "answer": a.text,
        "intent": a.intent,
        "provider": a.provider,
        "data": records(a.table) if a.table is not None else [],
        "suggestions": a.suggestions,
    }


@app.get("/api/weekly-summary", dependencies=router_deps)
def weekly_summary_route(db: Session = Depends(get_db)):
    from .ai import weekly_summary

    text, provider = weekly_summary(db)
    return {"markdown": text, "provider": provider}


@app.post("/api/demo", dependencies=router_deps)
def demo(db: Session = Depends(get_db)):
    from .demo import load_demo

    return load_demo(db)
