from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shopstock import api
from shopstock.db import make_engine, session_factory
from shopstock.demo import load_demo

from .conftest import AS_OF


@pytest.fixture(scope="module")
def api_engine():
    engine = make_engine("sqlite:///:memory:")
    s = session_factory(engine)()
    load_demo(s, as_of=AS_OF)
    s.commit()
    s.close()
    return engine


@pytest.fixture()
def client(api_engine, monkeypatch):
    factory = session_factory(api_engine)

    def get_db():
        s = factory()
        try:
            yield s
            s.commit()
        finally:
            s.close()

    api.app.dependency_overrides[api.get_db] = get_db
    monkeypatch.delenv("SSP_API_KEY", raising=False)
    yield TestClient(api.app)
    api.app.dependency_overrides.clear()


def test_health(client):
    assert client.get("/health").json()["status"] == "ok"


def test_summary(client):
    r = client.get("/api/summary?days=30").json()
    assert r["sales"]["orders"] > 100
    assert r["inventory"]["out_of_stock"] >= 1
    assert "net_profit" in r["change_pct"]


def test_plan_and_alerts(client):
    items = client.get("/api/plan?only_reorder=true").json()["items"]
    assert items and all(i["order_qty"] > 0 for i in items)
    alerts = client.get("/api/alerts").json()
    assert alerts[0]["severity"] == "critical"


def test_forecast(client):
    r = client.get("/api/forecast/PP-C-BAL-8?horizon=30").json()
    assert r["method"] == "seasonal" and len(r["forecast"]) == 30
    assert client.get("/api/forecast/NOPE").status_code == 404


def test_profit(client):
    r = client.get("/api/profit?days=30").json()
    assert r["products"] and len(r["daily"]) == 30


def test_import_upload(client, sample_dir):
    with open(sample_dir / "suppliers_template.csv", "rb") as f:
        r = client.post("/api/import", files={"file": ("suppliers.csv", f, "text/csv")})
    assert r.status_code == 200 and r.json()["kind"] == "suppliers"
    bad = client.post("/api/import", files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")})
    assert bad.status_code == 400


def test_purchase_order_flow(client):
    created = client.post("/api/purchase-orders/draft").json()["created"]
    assert created
    po_id = created[0]["id"]
    pdf = client.get(f"/api/purchase-orders/{po_id}/pdf")
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF")
    assert "subject" in client.get(f"/api/purchase-orders/{po_id}/email").json()
    assert client.post(f"/api/purchase-orders/{po_id}/mark-sent").json()["status"] == "sent"
    assert client.post(f"/api/purchase-orders/{po_id}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/api/purchase-orders/{po_id}/explode").status_code == 404


def test_settings_and_suppliers(client):
    r = client.put("/api/settings", json={"service_level": 0.97})
    assert r.json()["service_level"] == 0.97
    assert client.put("/api/settings", json={"hack": 1}).status_code == 400
    assert client.put("/api/suppliers", json={"name": "New Co", "lead_time_days": 5}).status_code == 200
    assert any(s["name"] == "New Co" for s in client.get("/api/suppliers").json())
    assert client.patch("/api/products/PP-A-MAT", json={"cost": 4.0}).json()["ok"]
    assert client.patch("/api/products/PP-A-MAT", json={"supplier": "Nobody"}).status_code == 404


def test_api_key(client, monkeypatch):
    monkeypatch.setenv("SSP_API_KEY", "secret")
    assert client.get("/api/products").status_code == 401
    assert client.get("/api/products", headers={"X-API-Key": "secret"}).status_code == 200
    assert client.get("/health").status_code == 200


def test_ask_and_weekly_summary(client, monkeypatch):
    monkeypatch.setenv("SSP_LLM_PROVIDER", "offline")
    r = client.post("/api/ask", json={"question": "What should I reorder this week?"}).json()
    assert r["intent"] == "reorder" and r["data"]
    w = client.get("/api/weekly-summary").json()
    assert "Pine & Pour" in w["markdown"]
