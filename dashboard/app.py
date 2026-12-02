"""shop-stock-pilot dashboard — run with: streamlit run dashboard/app.py"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy import func, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))  # run without installing

from shopstock import __version__  # noqa: E402
from shopstock.analytics import daily_kpis, pct_change, profit_report  # noqa: E402
from shopstock.db import session_scope, set_setting  # noqa: E402
from shopstock.engine.alerts import build_alerts  # noqa: E402
from shopstock.inventory_kpis import inventory_kpis  # noqa: E402
from shopstock.models import Order, Product, PurchaseOrder, Setting, Supplier  # noqa: E402
from shopstock.planner import build_plan, effective_settings, reorder_list  # noqa: E402

st.set_page_config(page_title="shop-stock-pilot", page_icon="📦", layout="wide")

# Validated categorical palette (see dataviz reference): slot 1 blue, slot 2 orange; red for losses.
BLUE, ORANGE, RED, GRAY = "#257de0", "#f47230", "#ec4647", "#8a8a8a"
STATUS_LABEL = {
    "out_of_stock": "🔴 Out of stock",
    "reorder_now": "🟠 Reorder now",
    "reorder_soon": "🟡 Reorder soon",
    "ok": "🟢 OK",
    "overstock": "🔵 Overstock",
    "no_demand": "⚪ No demand",
}
SEVERITY_ICON = {"critical": "🔴", "warning": "🟠", "info": "🔵"}


# ---------------------------------------------------------------------------------------------
# data loading (cached; cache key changes whenever the data changes)
# ---------------------------------------------------------------------------------------------


def data_version() -> tuple:
    with session_scope() as s:
        return (
            s.scalar(select(func.count()).select_from(Order)),
            s.scalar(select(func.max(Order.id))),
            s.scalar(select(func.sum(Product.on_hand))),
            s.scalar(select(func.sum(Product.on_order))),
            s.scalar(select(func.sum(Product.cost))),
            s.scalar(select(func.count()).select_from(Product)),
            s.scalar(select(func.count()).select_from(PurchaseOrder)),
            tuple(s.execute(select(Setting.key, Setting.value)).all()),
        )


@st.cache_data(show_spinner="Crunching your numbers…")
def load_plan(_v: tuple):
    with session_scope() as s:
        p = build_plan(s)
        stt = effective_settings(s)
    return p, stt


@st.cache_data(show_spinner=False)
def load_profit(_v: tuple, days: int | None = None, start: date | None = None, end: date | None = None):
    with session_scope() as s:
        return profit_report(s, start=start, end=end, days=days or 30)


def refresh() -> None:
    st.cache_data.clear()


def has_data() -> bool:
    with session_scope() as s:
        return bool(s.scalar(select(func.count()).select_from(Product)))


def money(v, cur: str = "$", decimals: int = 0) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "–"
    sign = "-" if v < 0 else ""
    return f"{sign}{cur}{abs(v):,.{decimals}f}"


def delta(cur, prev) -> str | None:
    p = pct_change(cur, prev)
    return None if p is None else f"{p:+.1f}% vs previous"


def weekly(s: pd.Series, from_start: bool = False) -> pd.Series:
    """Sum into complete 7-day buckets (ending on the last day, or starting on the first)."""
    n = len(s) // 7
    if n == 0:
        return s.iloc[0:0]
    s = s.iloc[: n * 7] if from_start else s.iloc[-n * 7 :]
    vals = s.to_numpy().reshape(n, 7).sum(axis=1)
    idx = s.index[0::7] if from_start else s.index[6::7]
    return pd.Series(vals, index=idx)


def style_fig(fig: go.Figure, height: int = 320) -> go.Figure:
    fig.update_layout(
        height=height,
        margin=dict(l=10, r=10, t=30, b=10),
        hovermode="x unified",
        legend=dict(orientation="h", y=1.12, x=0),
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(size=13),
    )
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(gridcolor="rgba(128,128,128,0.15)", zeroline=False)
    return fig


# ---------------------------------------------------------------------------------------------
# pages
# ---------------------------------------------------------------------------------------------


def page_welcome():
    st.title("📦 Welcome to shop-stock-pilot")
    st.write("Know **what to reorder, how much, and which products really make money** — free, on your own computer.")
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("👀 Just looking?")
        st.write("Load a sample candle store with 2 years of sales to see everything working.")
        if st.button("Load the demo store", type="primary", use_container_width=True):
            from shopstock.demo import load_demo

            with st.spinner("Building the demo store…"), session_scope() as s:
                load_demo(s)
            refresh()
            st.rerun()
    with c2:
        st.subheader("🛍️ Use my store")
        st.write("Upload your Shopify / WooCommerce / Etsy exports, or connect your store's API.")
        if st.button("Add my data", use_container_width=True):
            st.switch_page(PAGES["data"])


def page_overview():
    v = data_version()
    plan, stt = load_plan(v)
    cur = "$" if stt.currency == "USD" else stt.currency + " "
    st.title(f"🏠 {stt.store_name}")
    days = (
        st.segmented_control("Period", [7, 30, 90, 365], default=30, format_func=lambda d: f"Last {d} days", key="ov_days") or 30
    )
    rep = load_profit(v, days=days, end=plan.as_of)
    sm, prev = rep.summary, rep.previous or {}
    inv = inventory_kpis(plan.table, stt.overstock_days, stt.dead_stock_days)

    st.caption(f"Data up to **{plan.as_of:%B %d, %Y}** · {rep.start:%b %d} – {rep.end:%b %d}")

    c = st.columns(4)
    c[0].metric("Net revenue", money(sm["net_revenue"], cur), delta(sm["net_revenue"], prev.get("net_revenue")))
    c[1].metric(
        "Net profit (after everything)",
        money(sm["net_profit"], cur),
        delta(sm["net_profit"], prev.get("net_profit")),
        help="Revenue minus product cost, discounts, refunds, fees, shipping and ads.",
    )
    c[2].metric(
        "Net margin",
        f"{sm['net_margin_pct']:.1f}%",
        f"{sm['net_margin_pct'] - prev.get('net_margin_pct', 0):+.1f} pts" if prev else None,
    )
    c[3].metric(
        "Orders", f"{sm['orders']:,}", delta(sm["orders"], prev.get("orders")), help=f"Average order {money(sm['aov'], cur, 2)}"
    )
    c = st.columns(4)
    c[0].metric("Stock value (at cost)", money(inv["inventory_value"], cur))
    c[1].metric(
        "Cash stuck in extra stock",
        money(inv["excess_value"] + inv["dead_stock_value"], cur),
        help=f"More than {stt.overstock_days} days of stock, or no sales in {stt.dead_stock_days}+ days.",
    )
    c[2].metric("Products to reorder", inv["to_reorder"], help=f"{money(inv['reorder_value'], cur)} at cost")
    c[3].metric("Out of stock now", inv["out_of_stock"], delta=None)

    left, right = st.columns([3, 2])
    with left:
        st.subheader("Revenue and profit")
        d = daily_kpis(rep)
        if not d.empty:
            if days >= 90:
                d = d.set_index("date").resample("W-MON", label="left").sum().reset_index()
            fig = go.Figure()
            fig.add_scatter(x=d["date"], y=d["net_revenue"], name="Net revenue", line=dict(color=BLUE, width=2))
            fig.add_scatter(x=d["date"], y=d["net_profit"], name="Net profit", line=dict(color=ORANGE, width=2))
            fig.update_yaxes(tickprefix=cur)
            st.plotly_chart(style_fig(fig), use_container_width=True)
    with right:
        st.subheader("Needs your attention")
        alerts = build_alerts(plan.table, rep.by_product, stt.overstock_days, stt.dead_stock_days, cur)
        if not alerts:
            st.success("Nothing urgent. 🎉")
        for a in alerts[:6]:
            with st.container(border=True):
                st.markdown(f"{SEVERITY_ICON[a.severity]} **{a.title}**  \n{a.message}  \n→ _{a.action}_")
        if len(alerts) > 6:
            st.caption(f"+ {len(alerts) - 6} more on the Inventory page")

    st.subheader("Best and worst products (net profit)")
    bp = rep.by_product
    if not bp.empty:
        n = min(8, len(bp))
        both = pd.concat([bp.head(n), bp.tail(n)]).drop_duplicates("sku").sort_values("net_profit")
        fig = go.Figure(
            go.Bar(
                x=both["net_profit"],
                y=both["name"],
                orientation="h",
                marker_color=np.where(both["net_profit"] < 0, RED, BLUE),
                text=[money(x, cur) for x in both["net_profit"]],
                textposition="outside",
                hovertemplate="%{y}<br>Net profit %{x:$,.0f}<extra></extra>",
            )
        )
        fig.update_xaxes(tickprefix=cur)
        st.plotly_chart(style_fig(fig, 40 + 28 * len(both)), use_container_width=True)


def page_reorder():
    v = data_version()
    plan, stt = load_plan(v)
    cur = "$"
    st.title("🛒 What to reorder")
    st.caption(
        f"Based on sales up to {plan.as_of:%b %d, %Y}, a {stt.service_level:.0%} service level and "
        f"ordering every {stt.review_period_days} days. Change these in Data & Settings."
    )
    todo = reorder_list(plan)
    if todo.empty:
        st.success("Nothing needs reordering right now. 🎉")
        return
    c = st.columns(3)
    c[0].metric("Products to order", len(todo))
    c[1].metric("Total at cost", money(todo["order_value"].sum(), cur))
    c[2].metric("Suppliers", todo["supplier"].replace("", "No supplier").nunique())
    show = todo.assign(status=todo["status"].map(STATUS_LABEL))[
        [
            "status",
            "name",
            "sku",
            "supplier",
            "on_hand",
            "on_order",
            "order_qty",
            "order_value",
            "days_of_cover",
            "stockout_in_days",
            "lead_time_days",
            "reason",
        ]
    ]
    st.dataframe(
        show,
        hide_index=True,
        use_container_width=True,
        column_config={
            "status": "Status",
            "name": "Product",
            "sku": "SKU",
            "supplier": "Supplier",
            "on_hand": "In stock",
            "on_order": "On order",
            "order_qty": st.column_config.NumberColumn("Order qty", help="Rounded to MOQ / case pack"),
            "order_value": st.column_config.NumberColumn("Cost", format="$%.0f"),
            "days_of_cover": st.column_config.NumberColumn("Days of stock", format="%.0f"),
            "stockout_in_days": st.column_config.NumberColumn("Runs out in (days)", format="%d"),
            "lead_time_days": "Supplier days",
            "reason": st.column_config.TextColumn("Why", width="large"),
        },
    )
    st.download_button("⬇️ Download as CSV", todo.to_csv(index=False), "reorder_list.csv", "text/csv")
    if st.button("📝 Create draft purchase orders", type="primary"):
        from shopstock.purchase_orders import draft_purchase_orders

        with session_scope() as s:
            res = draft_purchase_orders(s, plan)
            msg = f"Created {len(res.created)} draft purchase orders: " + ", ".join(po.number for po in res.created)
        refresh()
        st.success(msg + " — see Suppliers & POs.")
        for w in res.warnings:
            st.warning(w)

    with st.expander("How is this calculated?"):
        st.markdown(
            "- **Forecast**: last year's seasonal pattern × your recent sales level × weekday pattern "
            "(slow sellers use an intermittent-demand method).\n"
            "- **Safety stock** = z × √(lead time × daily variability² + daily demand² × lead-time variability²).\n"
            "- **Reorder point** = expected sales during the supplier's lead time + safety stock.\n"
            "- **Order quantity** covers lead time + time until your next order + safety stock, minus what you "
            "have and what's already on order, rounded up to the supplier's minimum and case size."
        )


def page_forecast():
    v = data_version()
    plan, stt = load_plan(v)
    t = plan.table
    st.title("📈 Demand forecast")
    if t.empty:
        st.info("No products yet.")
        return
    labels = {r.sku: f"{r.name} ({r.sku})" for r in t.itertuples()}
    default = reorder_list(plan)["sku"].iloc[0] if not reorder_list(plan).empty else t["sku"].iloc[0]
    sku = st.selectbox("Product", list(labels), index=list(labels).index(default), format_func=labels.get)
    row = t.set_index("sku").loc[sku]
    fc, hist = plan.forecasts[sku], plan.history[sku]

    st.markdown(f"**{STATUS_LABEL.get(row['status'], row['status'])}** — {row['reason']}")
    c = st.columns(5)
    c[0].metric("Expected next 30 days", f"{fc.total(30):,.0f}")
    c[1].metric("Sold last 30 days", f"{row['units_sold_30']:,}")
    c[2].metric("In stock", f"{row['on_hand']:,}", f"+{row['on_order']} on order" if row["on_order"] else None)
    c[3].metric("Reorder point", f"{row['reorder_point']:,.0f}")
    c[4].metric("Suggested order", f"{row['order_qty']:,}")
    for note in fc.notes:
        st.caption(f"ℹ️ {note}")

    weeks = (
        st.segmented_control("Show", [26, 52, 104], default=52, format_func=lambda w: f"{w} weeks history", key="fc_weeks") or 52
    )
    hw = weekly(hist.iloc[-weeks * 7 :])
    fw = weekly(fc.series().iloc[:91], from_start=True)
    band = 1.2816 * fc.sigma_daily * np.sqrt(7)  # 80% interval for a week
    fig = go.Figure()
    fig.add_scatter(
        x=list(fw.index) + list(fw.index[::-1]),
        y=list(fw + band) + list((fw - band).clip(lower=0)[::-1]),
        fill="toself",
        fillcolor="rgba(244,114,48,0.15)",
        line=dict(width=0),
        name="Likely range (80%)",
        hoverinfo="skip",
    )
    fig.add_scatter(x=hw.index, y=hw.values, name="Units sold per week", line=dict(color=BLUE, width=2))
    fig.add_scatter(x=fw.index, y=fw.values, name="Forecast", line=dict(color=ORANGE, width=2, dash="dash"))
    st.plotly_chart(style_fig(fig, 360), use_container_width=True)

    st.subheader("Projected stock")
    proj_days = 120
    stock = row["on_hand"] - np.cumsum(fc.daily[:proj_days])
    idx = pd.date_range(fc.start, periods=proj_days)
    fig2 = go.Figure()
    fig2.add_scatter(x=idx, y=stock, name="Stock if you don't reorder", line=dict(color=BLUE, width=2))
    fig2.add_scatter(
        x=idx, y=[row["reorder_point"]] * proj_days, name="Reorder point", line=dict(color=GRAY, width=2, dash="dot")
    )
    lt = int(row["lead_time_days"])
    fig2.add_vline(x=pd.Timestamp(fc.start) + pd.Timedelta(days=lt), line=dict(color=GRAY, width=1, dash="dash"))
    fig2.add_annotation(
        x=pd.Timestamp(fc.start) + pd.Timedelta(days=lt),
        y=max(stock.max(), 1),
        showarrow=False,
        text=f"New order would arrive (+{lt} days)",
        xanchor="left",
        font=dict(size=12),
    )
    st.plotly_chart(style_fig(fig2, 300), use_container_width=True)


def page_profit():
    v = data_version()
    plan, stt = load_plan(v)
    cur = "$"
    st.title("💰 True profit")
    c1, c2 = st.columns([2, 3])
    with c1:
        rng = st.date_input("Period", (plan.as_of - timedelta(days=89), plan.as_of), max_value=plan.as_of)
    if not isinstance(rng, tuple) or len(rng) != 2:
        st.stop()
    rep = load_profit(v, start=rng[0], end=rng[1])
    sm = rep.summary
    steps = [
        ("Revenue", sm["revenue"]),
        ("Discounts", -sm.get("discounts", 0)),
        ("Refunds", -sm.get("refunds", 0)),
        ("Product cost", -sm["cogs"]),
        ("Fees", -sm["fees"]),
        ("Shipping", -sm["shipping"]),
        ("Ads", -sm["ads"]),
    ]
    fig = go.Figure(
        go.Waterfall(
            x=[s[0] for s in steps] + ["Net profit"],
            y=[s[1] for s in steps] + [sm["net_profit"]],
            measure=["absolute"] + ["relative"] * (len(steps) - 1) + ["total"],
            text=[money(s[1], cur) for s in steps] + [money(sm["net_profit"], cur)],
            textposition="outside",
            increasing=dict(marker_color=BLUE),
            decreasing=dict(marker_color=RED),
            totals=dict(marker_color=BLUE),
            connector=dict(line=dict(color="rgba(128,128,128,0.4)", width=1)),
        )
    )
    fig.update_yaxes(tickprefix=cur)
    fig.update_layout(showlegend=False)
    st.plotly_chart(style_fig(fig, 360), use_container_width=True)
    st.caption(
        f"Net margin **{sm['net_margin_pct']}%** · gross margin {sm['gross_margin_pct']}% · "
        f"{sm['orders']:,} orders · average order {money(sm['aov'], cur, 2)}"
    )

    st.subheader("Per product")
    bp = rep.by_product
    st.dataframe(
        bp,
        hide_index=True,
        use_container_width=True,
        column_config={
            "sku": "SKU",
            "name": "Product",
            "quantity": "Units",
            **{
                c: st.column_config.NumberColumn(label, format="$%.0f")
                for c, label in [
                    ("revenue", "Revenue"),
                    ("discounts", "Discounts"),
                    ("refunds", "Refunds"),
                    ("net_revenue", "Net revenue"),
                    ("cogs", "Product cost"),
                    ("gross_profit", "Gross profit"),
                    ("fees", "Fees"),
                    ("shipping", "Shipping"),
                    ("ads", "Ads"),
                    ("net_profit", "Net profit"),
                ]
            },
            "margin_pct": st.column_config.ProgressColumn("Net margin", format="%.0f%%", min_value=-50, max_value=100),
            "profit_per_unit": st.column_config.NumberColumn("Profit / unit", format="$%.2f"),
        },
    )
    st.download_button("⬇️ Download CSV", bp.to_csv(index=False), "profit_by_product.csv", "text/csv")
    with st.expander("Where do fees and shipping numbers come from?"):
        st.markdown(
            f"- **Payment fees**: real fees from your export when available, otherwise {stt.payment_fee_pct}% + "
            f"${stt.payment_fee_fixed:.2f} per order (Shopify/Woo) or Etsy's 6.5% + 3% + $0.25 + $0.20 listing.\n"
            "- **Shipping**: label cost minus what the customer paid for shipping, split by units in the order.\n"
            "- **Ads**: spend tagged with a SKU goes to that product; the rest is split by revenue.\n"
            "- **Product cost (COGS)**: cost at time of sale if your export has it, otherwise the product's current cost."
        )


def page_inventory():
    v = data_version()
    plan, stt = load_plan(v)
    cur = "$"
    t = plan.table
    st.title("📦 Inventory health")
    inv = inventory_kpis(t, stt.overstock_days, stt.dead_stock_days)
    c = st.columns(4)
    c[0].metric("Stock value (cost)", money(inv["inventory_value"], cur))
    c[1].metric("Retail value", money(inv["retail_value"], cur))
    c[2].metric("Excess stock", money(inv["excess_value"], cur), help=f"Beyond {stt.overstock_days} days of sales")
    c[3].metric("Dead stock", money(inv["dead_stock_value"], cur), help=f"No sales in {stt.dead_stock_days}+ days")

    rep = load_profit(v, days=90, end=plan.as_of)
    alerts = build_alerts(t, rep.by_product, stt.overstock_days, stt.dead_stock_days, cur)
    st.subheader(f"Alerts ({len(alerts)})")
    kinds = sorted({a.kind for a in alerts})
    pick = (
        st.pills("Filter", kinds, selection_mode="multi", default=kinds, format_func=lambda k: k.replace("_", " ").title())
        if kinds
        else []
    )
    for a in [a for a in alerts if a.kind in (pick or kinds)]:
        st.markdown(f"{SEVERITY_ICON[a.severity]} **{a.title}** — {a.message} → _{a.action}_")

    st.subheader("All products")
    statuses = st.multiselect("Status", list(STATUS_LABEL), default=list(STATUS_LABEL), format_func=STATUS_LABEL.get)
    show = t[t["status"].isin(statuses)].assign(status=lambda d: d["status"].map(STATUS_LABEL))
    st.dataframe(
        show[
            [
                "status",
                "name",
                "sku",
                "category",
                "on_hand",
                "on_order",
                "days_of_cover",
                "avg_daily_demand",
                "units_sold_90",
                "inventory_value",
                "last_sale",
                "method",
            ]
        ],
        hide_index=True,
        use_container_width=True,
        column_config={
            "inventory_value": st.column_config.NumberColumn("Stock value", format="$%.0f"),
            "days_of_cover": st.column_config.NumberColumn("Days of stock", format="%.0f"),
            "avg_daily_demand": st.column_config.NumberColumn("Sells / day", format="%.2f"),
            "method": "Forecast method",
        },
    )

    if "category" in t and t["category"].astype(bool).any():
        st.subheader("Stock value by category")
        cat = t.groupby(t["category"].replace("", "Uncategorized"))["inventory_value"].sum().sort_values()
        fig = go.Figure(
            go.Bar(
                x=cat.values,
                y=cat.index,
                orientation="h",
                marker_color=BLUE,
                text=[money(x, cur) for x in cat.values],
                textposition="outside",
            )
        )
        fig.update_xaxes(tickprefix=cur)
        st.plotly_chart(style_fig(fig, 60 + 32 * len(cat)), use_container_width=True)


def page_suppliers():
    from shopstock import purchase_orders as pos

    v = data_version()
    plan, stt = load_plan(v)
    st.title("🚚 Suppliers & purchase orders")
    tab_po, tab_sup = st.tabs(["Purchase orders", "Suppliers"])
    with tab_po, session_scope() as s:
        orders = s.scalars(select(PurchaseOrder).order_by(PurchaseOrder.id.desc())).all()
        if st.button("📝 Draft POs for everything to reorder", type="primary"):
            res = pos.draft_purchase_orders(s, plan)
            s.commit()
            refresh()
            st.success(f"Created {len(res.created)} drafts.")
            for w in res.warnings:
                st.warning(w)
            st.rerun()
        if not orders:
            st.info("No purchase orders yet.")
        for po in orders:
            icon = {"draft": "📝", "sent": "📨", "received": "✅", "cancelled": "✖️"}.get(po.status, "")
            with st.expander(
                f"{icon} {po.number} · {po.supplier.name} · {money(pos.po_total(po), '$', 2)} · {po.status.title()}",
                expanded=po.status == "draft",
            ):
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "SKU": ln.sku,
                                "Product": ln.name,
                                "Qty": ln.quantity,
                                "Unit cost": ln.unit_cost,
                                "Total": ln.quantity * ln.unit_cost,
                            }
                            for ln in po.lines
                        ]
                    ),
                    hide_index=True,
                    use_container_width=True,
                    column_config={
                        "Unit cost": st.column_config.NumberColumn(format="$%.2f"),
                        "Total": st.column_config.NumberColumn(format="$%.2f"),
                    },
                )
                subject, body = pos.po_email(po, stt)
                cols = st.columns(5)
                cols[0].download_button("⬇️ PDF", pos.po_pdf(po, stt), f"{po.number}.pdf", "application/pdf", key=f"pdf{po.id}")
                if po.status == "draft":
                    if cols[1].button(
                        "Mark as sent", key=f"sent{po.id}", help="Use after you email it yourself. Adds the units to 'on order'."
                    ):
                        pos.mark_sent(s, po)
                        s.commit()
                        refresh()
                        st.rerun()
                    if (
                        pos.email_configured(stt)
                        and po.supplier.email
                        and cols[2].button(f"Email to {po.supplier.email}", key=f"email{po.id}")
                    ):
                        try:
                            pos.send_po(s, po)
                            s.commit()
                            refresh()
                            st.rerun()
                        except Exception as e:  # noqa: BLE001
                            st.error(f"Couldn't send: {e}")
                if po.status in ("draft", "sent") and cols[3].button(
                    "Mark received", key=f"recv{po.id}", help="Adds the units to stock."
                ):
                    pos.mark_received(s, po)
                    s.commit()
                    refresh()
                    st.rerun()
                if po.status in ("draft", "sent") and cols[4].button("Cancel", key=f"cancel{po.id}"):
                    pos.cancel(s, po)
                    s.commit()
                    refresh()
                    st.rerun()
                st.text_area("Email text (copy & paste)", f"Subject: {subject}\n\n{body}", height=220, key=f"body{po.id}")

    with tab_sup:
        st.caption("Edit lead times, minimum order quantities and case packs — reorder quantities update instantly.")
        with session_scope() as s:
            sups = s.scalars(select(Supplier).order_by(Supplier.name)).all()
            df = pd.DataFrame(
                [
                    {
                        "id": x.id,
                        "name": x.name,
                        "email": x.email,
                        "contact_name": x.contact_name,
                        "lead_time_days": x.lead_time_days,
                        "lead_time_std_days": x.lead_time_std_days,
                        "moq": x.moq,
                        "case_pack": x.case_pack,
                        "min_order_value": x.min_order_value,
                        "notes": x.notes,
                    }
                    for x in sups
                ],
                columns=[
                    "id",
                    "name",
                    "email",
                    "contact_name",
                    "lead_time_days",
                    "lead_time_std_days",
                    "moq",
                    "case_pack",
                    "min_order_value",
                    "notes",
                ],
            )
        edited = st.data_editor(
            df,
            hide_index=True,
            num_rows="dynamic",
            use_container_width=True,
            disabled=["id"],
            column_config={
                "id": None,
                "name": "Supplier",
                "email": "Email",
                "contact_name": "Contact",
                "lead_time_days": st.column_config.NumberColumn("Lead time (days)", min_value=0),
                "lead_time_std_days": st.column_config.NumberColumn("Lead time ± days", min_value=0),
                "moq": st.column_config.NumberColumn("Min order qty", min_value=1),
                "case_pack": st.column_config.NumberColumn("Case pack", min_value=1),
                "min_order_value": st.column_config.NumberColumn("Min order $", min_value=0),
            },
        )
        if st.button("💾 Save suppliers"):
            with session_scope() as s:
                for r in edited.to_dict("records"):
                    if not r.get("name"):
                        continue
                    x = s.get(Supplier, int(r["id"])) if pd.notna(r.get("id")) else None
                    x = x or Supplier(name=r["name"])
                    for k in ["name", "email", "contact_name", "notes"]:
                        setattr(x, k, r.get(k) or "")
                    x.lead_time_days = int(r.get("lead_time_days") or 0)
                    x.lead_time_std_days = float(r.get("lead_time_std_days") or 0)
                    x.moq = max(int(r.get("moq") or 1), 1)
                    x.case_pack = max(int(r.get("case_pack") or 1), 1)
                    x.min_order_value = float(r.get("min_order_value") or 0)
                    s.add(x)
            refresh()
            st.success("Saved.")
            st.rerun()

        st.subheader("Product → supplier")
        with session_scope() as s:
            names = [x.name for x in s.scalars(select(Supplier).order_by(Supplier.name))]
            prods = s.scalars(select(Product).order_by(Product.sku)).all()
            pdf = pd.DataFrame(
                [
                    {
                        "sku": p.sku,
                        "name": p.name,
                        "supplier": p.supplier.name if p.supplier else None,
                        "cost": p.cost,
                        "on_hand": p.on_hand,
                    }
                    for p in prods
                ]
            )
        if pdf.empty:
            return
        ed = st.data_editor(
            pdf,
            hide_index=True,
            use_container_width=True,
            disabled=["sku", "name"],
            column_config={
                "supplier": st.column_config.SelectboxColumn("Supplier", options=names),
                "cost": st.column_config.NumberColumn("Unit cost", format="$%.2f", min_value=0),
                "on_hand": st.column_config.NumberColumn("In stock", min_value=0),
            },
            key="prod_sup",
        )
        if st.button("💾 Save products"):
            with session_scope() as s:
                by_name = {x.name: x for x in s.scalars(select(Supplier))}
                for r in ed.to_dict("records"):
                    p = s.scalar(select(Product).where(Product.sku == r["sku"]))
                    p.supplier = by_name.get(r["supplier"]) if r["supplier"] else None
                    p.cost = float(r["cost"] or 0)
                    p.on_hand = int(r["on_hand"] or 0)
            refresh()
            st.success("Saved.")
            st.rerun()


@st.cache_resource(ttl=60, show_spinner=False)
def _llm_label(_v: tuple) -> tuple[str, str]:
    from shopstock.ai import get_llm

    with session_scope() as s:
        llm = get_llm(effective_settings(s))
    return llm.provider, llm.label


def page_assistant():
    from shopstock.ai import ask, gather, weekly_summary
    from shopstock.purchase_orders import email_configured, send_email

    v = data_version()
    provider, label = _llm_label(v)
    st.title("🤖 Ask Stock Pilot")
    st.caption(
        f"Answers come from your own numbers. Writing style: **{label}**"
        + (
            " — install [Ollama](https://ollama.com) for free local AI, or add an OpenAI/Claude key in .env."
            if provider == "offline"
            else ""
        )
    )

    tab_chat, tab_week = st.tabs(["💬 Chat", "📰 Weekly summary"])
    with tab_week:
        if st.button("Write this week's summary", type="primary"):
            with st.spinner("Writing…"), session_scope() as s:
                st.session_state["weekly"] = weekly_summary(s)
        if "weekly" in st.session_state:
            text, who = st.session_state["weekly"]
            with st.container(border=True):
                st.markdown(text)
            st.caption(f"Written by {who}")
            c1, c2 = st.columns(2)
            c1.download_button("⬇️ Download (.md)", text, "weekly_summary.md", "text/markdown")
            with session_scope() as s:
                stt = effective_settings(s)
            if email_configured(stt) and stt.owner_email and c2.button(f"✉️ Email to {stt.owner_email}"):
                try:
                    send_email(stt, stt.owner_email, f"Weekly stock & profit summary — {stt.store_name}", text)
                    st.success("Sent.")
                except Exception as e:  # noqa: BLE001
                    st.error(f"Couldn't send: {e}")

    with tab_chat:
        history = st.session_state.setdefault("chat", [])
        box = st.container()
        question = None
        if not history:
            box.write("Try one of these:")
            cols = box.columns(3)
            for i, q in enumerate(
                [
                    "What should I reorder this week?",
                    "What will run out soon?",
                    "Which products lose money?",
                    "Where is my cash stuck?",
                    "How did we do this week?",
                    "Forecast for next month",
                ]
            ):
                if cols[i % 3].button(q, key=f"sugg{i}", use_container_width=True):
                    question = q
        question = st.chat_input("Ask about stock, reorders, profit…") or question
        with box:
            for msg in history:
                with st.chat_message(msg["role"]):
                    st.markdown(msg["content"])
                    if msg.get("table") is not None and not msg["table"].empty:
                        with st.expander("Data behind this answer"):
                            st.dataframe(msg["table"], hide_index=True, use_container_width=True)
            if question:
                with st.chat_message("user"):
                    st.markdown(question)
                with st.chat_message("assistant"), st.spinner("Thinking…"), session_scope() as s:
                    if "facts" not in st.session_state or st.session_state.get("facts_v") != v:
                        st.session_state["facts"], st.session_state["facts_v"] = gather(s), v
                    prior = [{"role": m_["role"], "content": m_["content"]} for m_ in history]
                    a = ask(s, question, prior, facts=st.session_state["facts"])
                    st.markdown(a.text)
                    if a.table is not None and not a.table.empty:
                        with st.expander("Data behind this answer"):
                            st.dataframe(a.table, hide_index=True, use_container_width=True)
                    st.caption(a.provider)
                history += [{"role": "user", "content": question}, {"role": "assistant", "content": a.text, "table": a.table}]
        if history and st.button("Clear chat"):
            st.session_state["chat"] = []
            st.rerun()


def page_data():
    from shopstock.importers import import_file

    st.title("⚙️ Data & settings")
    tab_import, tab_connect, tab_settings, tab_reset = st.tabs(["Import CSV", "Connect store", "Settings", "Demo / reset"])
    with tab_import:
        st.markdown(
            "Upload exports from your store. We detect the type automatically.\n\n"
            "- **Shopify**: Orders → Export (CSV for Excel), Products → Export, Products → Inventory → Export\n"
            "- **WooCommerce**: an orders export with one row per item (e.g. *Order Export* plugins), Products → Export\n"
            "- **Etsy**: Shop Manager → Settings → Options → Download Data → *Order Items* CSV\n"
            "- **Templates** for suppliers, stock levels and ad spend: see `sample_data/` on GitHub."
        )
        files = st.file_uploader("CSV or Excel files", type=["csv", "xlsx"], accept_multiple_files=True)
        c1, c2 = st.columns(2)
        kind = c1.selectbox("Type", ["auto-detect", "orders", "products", "inventory", "suppliers", "ad_spend"])
        platform = c2.selectbox("Platform", ["auto-detect", "shopify", "woocommerce", "etsy", "csv"])
        if files and st.button("Import", type="primary"):
            order = {"products": 0, "suppliers": 1, "inventory": 2, "orders": 3, "ad_spend": 4}
            for f in sorted(
                files, key=lambda f: order.get(kind, 9) if kind != "auto-detect" else (0 if "product" in f.name.lower() else 5)
            ):
                try:
                    with session_scope() as s:
                        if s.scalar(select(Setting.value).where(Setting.key == "demo_mode")) == "1":
                            from shopstock.demo import clear_data

                            clear_data(s)  # first real import replaces the demo store
                        res = import_file(
                            s,
                            f.getvalue(),
                            None if kind == "auto-detect" else kind,
                            None if platform == "auto-detect" else platform,
                            filename=f.name,
                        )
                    st.success(f"**{f.name}** — {res.summary()}")
                    for w in res.warnings:
                        st.warning(w)
                except ValueError as e:
                    st.error(f"**{f.name}** — {e}")
            refresh()

    with tab_connect:
        with session_scope() as s:
            stt = effective_settings(s)
        st.markdown("Connect with **read-only** API keys saved in your `.env` file (they never leave your computer).")
        c1, c2 = st.columns(2)
        with c1, st.container(border=True):
            st.subheader("Shopify")
            st.caption(
                "Settings → Apps → Develop apps → create app → scopes read_orders, read_all_orders, "
                "read_products, read_inventory → install → copy Admin API token."
            )
            ok = bool(stt.shopify_store and stt.shopify_token)
            st.write(
                "✅ Configured: " + stt.shopify_store
                if ok
                else "Not configured — set SHOPIFY_STORE and SHOPIFY_ACCESS_TOKEN in .env, then restart."
            )
            if ok and st.button("Sync Shopify now"):
                _sync("shopify")
        with c2, st.container(border=True):
            st.subheader("WooCommerce")
            st.caption("WooCommerce → Settings → Advanced → REST API → Add key (Read).")
            ok = bool(stt.woo_url and stt.woo_key)
            st.write(
                "✅ Configured: " + stt.woo_url
                if ok
                else "Not configured — set WOO_URL, WOO_CONSUMER_KEY and WOO_CONSUMER_SECRET in .env, then restart."
            )
            if ok and st.button("Sync WooCommerce now"):
                _sync("woocommerce")

    with tab_settings:
        with session_scope() as s:
            stt = effective_settings(s)
        with st.form("settings"):
            c1, c2 = st.columns(2)
            vals = {
                "store_name": c1.text_input("Store name", stt.store_name),
                "service_level": c1.slider(
                    "Service level — chance of not running out before a delivery",
                    0.80,
                    0.99,
                    float(stt.service_level),
                    0.01,
                    format="%.2f",
                ),
                "review_period_days": c1.number_input(
                    "How often do you place orders? (days)", 1, 90, int(stt.review_period_days)
                ),
                "default_lead_time_days": c1.number_input(
                    "Default supplier lead time (days)", 0, 180, int(stt.default_lead_time_days)
                ),
                "overstock_days": c1.number_input("Overstock after (days of stock)", 30, 720, int(stt.overstock_days)),
                "dead_stock_days": c1.number_input("Dead stock after (days without sales)", 30, 720, int(stt.dead_stock_days)),
                "payment_fee_pct": c2.number_input("Payment fee %", 0.0, 10.0, float(stt.payment_fee_pct), 0.1),
                "payment_fee_fixed": c2.number_input("Payment fee per order ($)", 0.0, 2.0, float(stt.payment_fee_fixed), 0.05),
                "platform_fee_pct": c2.number_input(
                    "Extra platform fee % (e.g. 3rd-party gateway)", 0.0, 10.0, float(stt.platform_fee_pct), 0.1
                ),
                "default_shipping_cost": c2.number_input(
                    "Your shipping label cost per order, if not in exports ($)",
                    0.0,
                    100.0,
                    float(stt.default_shipping_cost),
                    0.25,
                ),
            }
            if st.form_submit_button("Save settings", type="primary"):
                with session_scope() as s:
                    for k, val in vals.items():
                        set_setting(s, k, str(val))
                refresh()
                st.success("Saved.")

    with tab_reset:
        st.write("Reload the sample store, or wipe everything and start with your own data.")
        c1, c2 = st.columns(2)
        if c1.button("Reload demo store"):
            from shopstock.demo import load_demo

            with st.spinner("Loading…"), session_scope() as s:
                load_demo(s)
            refresh()
            st.success("Demo store loaded.")
        confirm = c2.checkbox("Yes, delete all my data")
        if c2.button("Start fresh", disabled=not confirm):
            from shopstock.demo import clear_data

            with session_scope() as s:
                clear_data(s)
            refresh()
            st.success("All data deleted.")


def _sync(platform: str) -> None:
    from shopstock.connectors import ShopifyError, WooError, sync_shopify, sync_woocommerce

    fn = sync_shopify if platform == "shopify" else sync_woocommerce
    try:
        with st.spinner(f"Syncing {platform}… (first sync can take a few minutes)"), session_scope() as s:
            results = fn(s, effective_settings(s))
        for r in results:
            st.success(r.summary())
        refresh()
    except (ShopifyError, WooError) as e:
        st.error(str(e))
    except Exception as e:  # noqa: BLE001
        st.error(f"Sync failed: {e}")


# ---------------------------------------------------------------------------------------------
# navigation
# ---------------------------------------------------------------------------------------------

PAGES = {
    "overview": st.Page(page_overview, title="Overview", icon="🏠", default=True),
    "reorder": st.Page(page_reorder, title="Reorder", icon="🛒", url_path="reorder"),
    "forecast": st.Page(page_forecast, title="Forecast", icon="📈", url_path="forecast"),
    "profit": st.Page(page_profit, title="Profit", icon="💰", url_path="profit"),
    "inventory": st.Page(page_inventory, title="Inventory", icon="📦", url_path="inventory"),
    "suppliers": st.Page(page_suppliers, title="Suppliers & POs", icon="🚚", url_path="suppliers"),
    "assistant": st.Page(page_assistant, title="Ask Stock Pilot", icon="🤖", url_path="assistant"),
    "data": st.Page(page_data, title="Data & settings", icon="⚙️", url_path="data"),
}


def main() -> None:
    if not has_data():
        nav = st.navigation([st.Page(page_welcome, title="Welcome", icon="👋", default=True), PAGES["data"]])
    else:
        nav = st.navigation(list(PAGES.values()))
        with session_scope() as s:
            if s.scalar(select(Setting.value).where(Setting.key == "demo_mode")) == "1":
                st.sidebar.info("🕯️ You're viewing the **demo store**. Import your own data in Data & settings.")
    st.sidebar.caption(f"shop-stock-pilot v{__version__} · [GitHub](https://github.com/Nishviprp/shop-stock-pilot)")
    nav.run()


main()
