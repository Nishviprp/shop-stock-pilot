"""Command line: `ssp demo`, `ssp import FILE`, `ssp plan`, `ssp backtest`."""

from __future__ import annotations

import argparse
import sys
from datetime import date

import pandas as pd

from . import __version__
from .db import session_scope


def _date(s: str) -> date:
    return date.fromisoformat(s)


def cmd_demo(args) -> int:
    from .demo import load_demo

    with session_scope() as s:
        stats = load_demo(s, as_of=args.as_of)
    print(
        f"Demo store loaded: {stats['orders']:,} orders, {stats['products']} products, "
        f"{stats['suppliers']} suppliers (data up to {stats['as_of']})."
    )
    return 0


def cmd_reset(args) -> int:
    from .demo import clear_data

    if not args.yes:
        print("This deletes ALL data in the database. Re-run with --yes to confirm.")
        return 1
    with session_scope() as s:
        clear_data(s)
    print("Database cleared.")
    return 0


def cmd_import(args) -> int:
    from .importers import import_file

    code = 0
    for path in args.files:
        try:
            with session_scope() as s:
                res = import_file(s, path, kind=args.kind, platform=args.platform)
            print(f"✔ {path}: {res.summary()}")
            for w in res.warnings:
                print(f"  ! {w}")
        except (ValueError, FileNotFoundError) as e:
            print(f"✘ {path}: {e}", file=sys.stderr)
            code = 1
    return code


def cmd_plan(args) -> int:
    from .planner import build_plan, reorder_list

    with session_scope() as s:
        plan = build_plan(s, as_of=args.as_of)
    t = reorder_list(plan) if not args.all else plan.table
    if t.empty:
        print(f"Nothing to reorder (as of {plan.as_of}).")
        return 0
    cols = [
        "sku",
        "name",
        "status",
        "on_hand",
        "on_order",
        "order_qty",
        "order_value",
        "days_of_cover",
        "stockout_in_days",
        "supplier",
    ]
    with pd.option_context("display.width", 200, "display.max_columns", 20, "display.max_colwidth", 32):
        print(f"As of {plan.as_of}:")
        print(t[cols].to_string(index=False))
    if not args.all:
        print(f"\nTotal to order: ${t['order_value'].sum():,.2f} at cost")
    return 0


def cmd_backtest(args) -> int:
    from .engine.forecast import backtest
    from .planner import build_plan

    with session_scope() as s:
        plan = build_plan(s, as_of=args.as_of)
    rows = []
    for sku, hist in plan.history.items():
        r = backtest(hist, holdout_days=args.days)
        rows.append({"sku": sku, **r})
    df = pd.DataFrame(rows)
    with pd.option_context("display.width", 200, "display.float_format", "{:.1f}".format):
        print(df.to_string(index=False))
    valid = df.dropna(subset=["total_error_pct"])
    if not valid.empty:
        print(
            f"\nMedian error on {args.days}-day totals: {valid['total_error_pct'].median():.1f}% "
            f"(naive last-{args.days}-days guess: {valid['naive_total_error_pct'].median():.1f}%)"
        )
    return 0


def cmd_sync(args) -> int:
    from .connectors import ShopifyError, WooError, sync_shopify, sync_woocommerce
    from .planner import effective_settings

    fn = sync_shopify if args.platform == "shopify" else sync_woocommerce
    try:
        with session_scope() as s:
            results = fn(s, effective_settings(s), since=args.since)
    except (ShopifyError, WooError) as e:
        print(f"✘ {e}", file=sys.stderr)
        return 1
    for r in results:
        print(f"✔ {r.summary()}")
    return 0


def cmd_profit(args) -> int:
    from .analytics import profit_report

    with session_scope() as s:
        r = profit_report(s, days=args.days)
    sm = r.summary
    print(
        f"{r.start} → {r.end}: {sm['orders']:,} orders, net revenue ${sm['net_revenue']:,.2f}, "
        f"net profit ${sm['net_profit']:,.2f} ({sm['net_margin_pct']}%)"
    )
    cols = ["sku", "name", "quantity", "net_revenue", "cogs", "fees", "shipping", "ads", "net_profit", "margin_pct"]
    with pd.option_context("display.width", 200, "display.max_colwidth", 30):
        print(r.by_product[cols].to_string(index=False))
    return 0


def cmd_alerts(args) -> int:
    from .analytics import profit_report
    from .engine.alerts import build_alerts
    from .planner import build_plan, effective_settings

    with session_scope() as s:
        st = effective_settings(s)
        plan = build_plan(s)
        prof = profit_report(s, days=90, compare=False)
    alerts = build_alerts(plan.table, prof.by_product, st.overstock_days, st.dead_stock_days)
    icons = {"critical": "🔴", "warning": "🟠", "info": "🔵"}
    for a in alerts:
        print(f"{icons[a.severity]} {a.title}\n   {a.message}\n   → {a.action}")
    if not alerts:
        print("No alerts — all good.")
    return 0


def cmd_po(args) -> int:
    from pathlib import Path

    from .planner import build_plan, effective_settings
    from .purchase_orders import draft_purchase_orders, po_email, po_pdf, po_total

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with session_scope() as s:
        st = effective_settings(s)
        res = draft_purchase_orders(s, build_plan(s))
        for po in res.created:
            (out / f"{po.number}.pdf").write_bytes(po_pdf(po, st))
            subject, body = po_email(po, st)
            (out / f"{po.number}-email.txt").write_text(
                f"To: {po.supplier.email}\nSubject: {subject}\n\n{body}", encoding="utf-8"
            )
            print(f"✔ {po.number} → {po.supplier.name}: {len(po.lines)} items, ${po_total(po):,.2f}")
    for w in res.warnings:
        print(f"! {w}")
    if res.created:
        print(f"Saved PDFs and email text to {out}/")
    else:
        print("Nothing to order right now.")
    return 0


def cmd_dashboard(args) -> int:
    import subprocess
    from pathlib import Path

    app = Path(__file__).resolve().parents[2] / "dashboard" / "app.py"
    if not app.exists():
        print("dashboard/app.py not found — run this from a clone of the repository.", file=sys.stderr)
        return 1
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(app),
        "--server.port",
        str(args.port),
        "--server.address",
        args.host,
        "--browser.gatherUsageStats",
        "false",
    ]
    return subprocess.call(cmd)


def cmd_api(args) -> int:
    import uvicorn

    uvicorn.run("shopstock.api:app", host=args.host, port=args.port)
    return 0


def cmd_summary(args) -> int:
    from .ai import weekly_summary
    from .planner import effective_settings
    from .purchase_orders import send_email

    with session_scope() as s:
        text, provider = weekly_summary(s)
        st = effective_settings(s)
    print(text)
    print(f"\n— written by: {provider}")
    if args.email:
        to = args.to or st.owner_email
        if not to:
            print("Set SSP_OWNER_EMAIL (or pass --to) to email the summary.", file=sys.stderr)
            return 1
        try:
            send_email(st, to, f"Weekly stock & profit summary — {st.store_name}", text)
        except Exception as e:  # noqa: BLE001
            print(f"✘ Email failed: {e}", file=sys.stderr)
            return 1
        print(f"✔ Emailed to {to}")
    return 0


def cmd_ask(args) -> int:
    from .ai import ask

    with session_scope() as s:
        a = ask(s, " ".join(args.question))
    print(a.text)
    print(f"\n— {a.provider}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ssp", description="shop-stock-pilot — inventory + profit copilot")
    p.add_argument("--version", action="version", version=f"shop-stock-pilot {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo", help="load the sample candle store (wipes existing data)")
    d.add_argument("--as-of", type=_date, default=None, help="last day of demo data (default: today)")
    d.set_defaults(func=cmd_demo)

    r = sub.add_parser("reset", help="delete all data")
    r.add_argument("--yes", action="store_true")
    r.set_defaults(func=cmd_reset)

    i = sub.add_parser("import", help="import CSV exports (Shopify, WooCommerce, Etsy, templates)")
    i.add_argument("files", nargs="+")
    i.add_argument("--kind", choices=["orders", "products", "inventory", "suppliers", "ad_spend"])
    i.add_argument("--platform", choices=["shopify", "woocommerce", "etsy", "csv"])
    i.set_defaults(func=cmd_import)

    pl = sub.add_parser("plan", help="show what to reorder")
    pl.add_argument("--as-of", type=_date, default=None)
    pl.add_argument("--all", action="store_true", help="show every product, not just reorders")
    pl.set_defaults(func=cmd_plan)

    b = sub.add_parser("backtest", help="check forecast accuracy on your own history")
    b.add_argument("--days", type=int, default=28)
    b.add_argument("--as-of", type=_date, default=None)
    b.set_defaults(func=cmd_backtest)

    sy = sub.add_parser("sync", help="pull orders + products from your store's API")
    sy.add_argument("platform", choices=["shopify", "woocommerce"])
    sy.add_argument("--since", type=_date, default=None, help="only orders created on/after this date")
    sy.set_defaults(func=cmd_sync)

    pr = sub.add_parser("profit", help="true profit per product")
    pr.add_argument("--days", type=int, default=30)
    pr.set_defaults(func=cmd_profit)

    al = sub.add_parser("alerts", help="stockout, overstock, dead stock, slow movers, money losers")
    al.set_defaults(func=cmd_alerts)

    po = sub.add_parser("po", help="draft purchase orders (PDF + email text) for everything to reorder")
    po.add_argument("--out", default="exports/purchase_orders")
    po.set_defaults(func=cmd_po)

    su = sub.add_parser("summary", help="weekly plain-English summary (optionally emailed)")
    su.add_argument("--email", action="store_true", help="email it (needs SMTP settings)")
    su.add_argument("--to", default=None, help="recipient (default: SSP_OWNER_EMAIL)")
    su.set_defaults(func=cmd_summary)

    ak = sub.add_parser("ask", help='ask a question, e.g. ssp ask "what should I reorder?"')
    ak.add_argument("question", nargs="+")
    ak.set_defaults(func=cmd_ask)

    da = sub.add_parser("dashboard", help="open the dashboard in your browser")
    da.add_argument("--port", type=int, default=8501)
    da.add_argument("--host", default="localhost")
    da.set_defaults(func=cmd_dashboard)

    ap = sub.add_parser("api", help="run the REST API (docs at /docs)")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1")
    ap.set_defaults(func=cmd_api)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
