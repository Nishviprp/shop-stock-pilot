from __future__ import annotations

from sqlalchemy import func, select

from shopstock.cli import main
from shopstock.db import set_setting
from shopstock.engine.forecast import backtest
from shopstock.models import Order, Product
from shopstock.planner import build_plan, effective_settings, reorder_list

from .conftest import AS_OF


def test_demo_has_realistic_volume(demo_session):
    n = demo_session.scalar(select(func.count()).select_from(Order))
    assert 5000 < n < 30000
    assert demo_session.scalar(select(func.count()).select_from(Product)) >= 20


def test_demo_plan_shows_every_status(demo_session):
    plan = build_plan(demo_session, as_of=AS_OF)
    t = plan.table.set_index("sku")
    assert plan.as_of == AS_OF
    assert t.loc["PP-C-CIN-8", "status"] == "out_of_stock"
    assert t.loc["PP-C-BAL-8", "status"] == "reorder_now"  # holiday bestseller, 6 days of cover
    assert t.loc["PP-C-SEA-8", "status"] == "overstock"  # summer scent in December
    assert t.loc["PP-C-PAT-8", "status"] == "no_demand"  # stopped selling
    assert t.loc["PP-C-BAL-8", "method"] == "seasonal"
    assert t.loc["PP-C-FIG-8", "method"] == "smoothed"  # launched ~110 days ago
    # Pumpkin Spice has 96 units already on order
    assert t.loc["PP-C-PUM-8", "on_order"] == 96


def test_reorder_quantities_respect_supplier_rules(demo_session):
    plan = build_plan(demo_session, as_of=AS_OF)
    t = reorder_list(plan)
    assert not t.empty
    assert t.iloc[0]["status"] == "out_of_stock"
    for _, row in t.iterrows():
        p = demo_session.scalar(select(Product).where(Product.sku == row["sku"]))
        assert row["order_qty"] >= p.supplier.moq
        assert row["order_qty"] % p.supplier.case_pack == 0


def test_higher_service_level_orders_more(demo_session):
    low = build_plan(demo_session, as_of=AS_OF, settings=effective_settings(demo_session))
    set_setting(demo_session, "service_level", "0.99")
    high = build_plan(demo_session, as_of=AS_OF)
    assert high.table["safety_stock"].sum() > low.table["safety_stock"].sum()


def test_forecast_accuracy_on_demo_beats_naive(demo_session):
    plan = build_plan(demo_session, as_of=AS_OF)
    errs, naive = [], []
    for hist in plan.history.values():
        r = backtest(hist, holdout_days=28)
        if r["total_error_pct"] == r["total_error_pct"]:  # not NaN
            errs.append(r["total_error_pct"])
            naive.append(r["naive_total_error_pct"])
    import statistics

    assert statistics.median(errs) < statistics.median(naive)
    assert statistics.median(errs) < 30


def test_cli_end_to_end(tmp_path, monkeypatch, capsys, sample_dir):
    from shopstock import db

    monkeypatch.setenv("SSP_DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    db.get_engine.cache_clear()
    assert main(["demo", "--as-of", "2026-12-01"]) == 0
    assert main(["plan"]) == 0
    out = capsys.readouterr().out
    assert "Balsam Fir Candle 8oz" in out and "Total to order" in out
    assert main(["reset", "--yes"]) == 0
    assert main(["import", str(sample_dir / "shopify_products_export.csv"), str(sample_dir / "shopify_orders_export.csv")]) == 0
    assert main(["plan", "--all"]) == 0
    db.get_engine.cache_clear()
