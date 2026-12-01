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
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
