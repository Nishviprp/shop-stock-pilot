"""Weekly plain-English summary + "ask your store" chat.

Every answer is built from real numbers first (offline, deterministic). If an LLM is available
it rewrites that grounded draft in friendlier words and answers follow-up phrasing — it is told
to use only the numbers it is given, and the data behind each answer is always shown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..analytics import ProfitReport, pct_change, profit_report
from ..config import Settings
from ..engine.alerts import Alert, build_alerts
from ..inventory_kpis import inventory_kpis
from ..models import PurchaseOrder
from ..planner import PlanResult, build_plan, effective_settings, reorder_list
from .llm import LLM, LLMError, get_llm

SYSTEM_PROMPT = (
    "You are Stock Pilot, a friendly inventory and profit assistant for a small online store owner who is not "
    "technical. Answer in plain English, short and concrete (bullets are fine, max ~150 words). "
    "Use ONLY the facts in the DATA section. Copy numbers exactly; never invent products, quantities, dates or "
    "money amounts. If the data doesn't answer the question, say so and suggest which page of the dashboard to "
    "check. Never claim you placed orders or sent emails."
)


@dataclass
class Facts:
    settings: Settings
    plan: PlanResult
    week: ProfitReport
    month: ProfitReport
    alerts: list[Alert]
    reorder: pd.DataFrame
    inventory: dict
    open_pos: list[dict]

    @property
    def as_of(self) -> date:
        return self.plan.as_of


def gather(session: Session) -> Facts:
    s = effective_settings(session)
    plan = build_plan(session)
    week = profit_report(session, end=plan.as_of, days=7)
    month = profit_report(session, end=plan.as_of, days=30)
    quarter = profit_report(session, end=plan.as_of, days=90, compare=False)
    alerts = build_alerts(plan.table, quarter.by_product, s.overstock_days, s.dead_stock_days)
    pos = []
    for po in session.scalars(select(PurchaseOrder).where(PurchaseOrder.status.in_(["draft", "sent"]))):
        pos.append(
            {
                "number": po.number,
                "supplier": po.supplier.name,
                "status": po.status,
                "expected": po.expected_at,
                "units": sum(ln.quantity for ln in po.lines),
                "value": round(sum(ln.quantity * ln.unit_cost for ln in po.lines), 2),
            }
        )
    return Facts(
        s, plan, week, month, alerts, reorder_list(plan), inventory_kpis(plan.table, s.overstock_days, s.dead_stock_days), pos
    )


def m(v: float) -> str:
    return f"-${abs(v):,.0f}" if v < 0 else f"${v:,.0f}"


def _chg(cur, prev) -> str:
    p = pct_change(cur, prev)
    if p is None:
        return ""
    word = "up" if p >= 0 else "down"
    return f" ({word} {abs(p):.0f}% vs the week before)"


# ---------------------------------------------------------------------------------------------
# weekly summary
# ---------------------------------------------------------------------------------------------


def weekly_summary_offline(f: Facts) -> str:
    w, prev = f.week.summary, f.week.previous or {}
    lines = [f"### {f.settings.store_name} — week of {f.week.start:%b %d} to {f.week.end:%b %d, %Y}", ""]
    if w["orders"]:
        lines.append(
            f"**Sales:** {m(w['net_revenue'])} from {w['orders']:,} orders{_chg(w['net_revenue'], prev.get('net_revenue'))}. "
            f"After product cost, fees, shipping and ads you kept **{m(w['net_profit'])}** "
            f"({w['net_margin_pct']:.0f}% margin)."
        )
        top = f.week.by_product.sort_values("quantity", ascending=False).head(3)
        if not top.empty:
            lines.append("")
            lines.append("**Best sellers:** " + ", ".join(f"{r['name']} ({int(r['quantity'])})" for _, r in top.iterrows()) + ".")
    else:
        lines.append("**Sales:** no orders this week.")
    lines.append("")

    urgent = [a for a in f.alerts if a.kind in ("stockout", "stockout_risk") and a.severity == "critical"]
    if not f.reorder.empty:
        lines.append(f"**Reorder this week:** {len(f.reorder)} products, about {m(f.reorder['order_value'].sum())} at cost.")
        for _, r in f.reorder.head(6).iterrows():
            flag = " ⚠️ urgent" if r["status"] in ("out_of_stock", "reorder_now") else ""
            lines.append(f"- {r['name']}: order **{int(r['order_qty'])}** from {r['supplier'] or 'your supplier'}{flag}")
        if len(f.reorder) > 6:
            lines.append(f"- …and {len(f.reorder) - 6} more on the Reorder page")
    else:
        lines.append("**Reorder this week:** nothing — stock levels look fine.")
    if urgent:
        lines.append("")
        lines.append("**Act today:** " + " ".join(f"{a.title}." for a in urgent[:3]))

    cash = f.inventory["excess_value"] + f.inventory["dead_stock_value"]
    if cash > 0:
        worst = [a for a in f.alerts if a.kind in ("dead_stock", "overstock")][:3]
        lines += [
            "",
            f"**Cash stuck in extra stock:** {m(cash)}"
            + (" — mostly " + ", ".join(a.name for a in worst) + "." if worst else "."),
        ]
    losers = [a for a in f.alerts if a.kind == "losing_money"]
    if losers:
        lines += [
            "",
            "**Losing money (last 90 days):** " + "; ".join(f"{a.name} (lost {m(a.money_at_stake)})" for a in losers[:3]) + ".",
        ]
    sent = [p for p in f.open_pos if p["status"] == "sent"]
    if sent:
        lines += [
            "",
            "**On the way:** "
            + "; ".join(
                f"{p['number']} from {p['supplier']} ({p['units']} units"
                + (f", due {p['expected']:%b %d})" if p["expected"] else ")")
                for p in sent
            )
            + ".",
        ]
    return "\n".join(lines)


INTRO_PROMPT = (
    "Write ONE or TWO short, warm sentences to open this week's store report for the owner: say how the week felt "
    "and what the single most important action is. Do NOT write any numbers, prices, quantities or dates — the exact "
    "figures follow below your sentences. Mention at most two product names, copied exactly from the DATA."
)


def _safe_intro(text: str, draft: str) -> str | None:
    """Keep an LLM intro only if it is short and contains no numbers (numbers come from the exact report)."""
    text = (text or "").strip().strip('"')
    if not text or len(text) > 400 or re.search(r"\d", text):
        return None
    return text


def weekly_summary(session: Session, llm: LLM | None = None) -> tuple[str, str]:
    """Returns (markdown, provider label).

    The report body is always the exact, computed text. An LLM (if available) only adds a short opening line
    without numbers — small local models are unreliable at copying figures.
    """
    f = gather(session)
    draft = weekly_summary_offline(f)
    llm = llm or get_llm(f.settings)
    if llm.provider == "offline":
        return draft, llm.label
    try:
        intro = _safe_intro(
            llm.complete(SYSTEM_PROMPT + " " + INTRO_PROMPT, [{"role": "user", "content": f"DATA:\n{draft}"}], max_tokens=120),
            draft,
        )
    except LLMError:
        return draft, "Offline (AI unavailable)"
    if not intro:
        return draft, "Offline (AI intro skipped)"
    heading, _, body = draft.partition("\n")
    return f"{heading}\n\n_{intro}_\n{body}", f"{llm.label} (intro only)"


# ---------------------------------------------------------------------------------------------
# chat
# ---------------------------------------------------------------------------------------------


@dataclass
class Answer:
    text: str
    intent: str
    table: pd.DataFrame | None = None
    provider: str = "Offline (built-in rules)"
    suggestions: list[str] = field(default_factory=list)


INTENTS: list[tuple[str, tuple[str, ...]]] = [
    ("suppliers", ("purchase order", " po ", " pos ", "on the way", "arriv", "supplier", "vendor", "lead time", "incoming")),
    (
        "reorder",
        (
            "reorder",
            "re order",
            "restock",
            "what should i order",
            "buy",
            "order this week",
            "how much should i order",
            "what to order",
        ),
    ),
    ("stockout", ("run out", "running out", "out of stock", "stockout", "sold out", "low stock", "low on")),
    ("cash", ("overstock", "dead stock", "too much stock", "slow", "cash", "tied up", "excess", "not selling")),
    ("losing", ("losing", "lose money", "unprofitable", "negative", "loss")),
    ("profit", ("profit", "margin", "money", "earn", "make", "revenue", "sales", "how are we doing", "how did")),
    ("best", ("best", "top", "most popular", "selling well", "bestseller", "best seller")),
    ("forecast", ("forecast", "expect", "next month", "next week", "predict", "demand", "holiday", "christmas")),
    ("summary", ("summary", "overview", "this week", "update", "report")),
]

SUGGESTIONS = [
    "What should I reorder this week?",
    "What will run out soon?",
    "Which products lose money?",
    "Where is my cash stuck?",
    "How did we do this week?",
]

STOP = {
    "the",
    "and",
    "for",
    "with",
    "candle",
    "candles",
    "how",
    "what",
    "many",
    "much",
    "does",
    "will",
    "should",
    "sell",
    "selling",
    "sold",
    "stock",
    "have",
    "left",
    "of",
    "my",
    "is",
    "are",
    "we",
    "do",
    "oz",
}


def detect_intent(q: str) -> str:
    ql = " " + re.sub(r"[^a-z0-9 ]", " ", q.lower()) + " "
    for intent, keys in INTENTS:
        if any(k in ql for k in keys):
            return intent
    return "general"  # not recognised -> the LLM (if any) answers from the store summary


def match_products(q: str, table: pd.DataFrame, limit: int = 3) -> pd.DataFrame:
    if table.empty:
        return table
    ql = q.lower()
    words = {w for w in re.findall(r"[a-z0-9&\-]+", ql) if len(w) >= 3 and w not in STOP}
    scores = []
    for _, r in table.iterrows():
        if str(r["sku"]).lower() in ql:
            scores.append(100)
            continue
        name_words = {w for w in re.findall(r"[a-z0-9&\-]+", str(r["name"]).lower()) if w not in STOP}
        scores.append(len(words & name_words))
    t = table.assign(_score=scores)
    best = t["_score"].max()
    if best < 1:
        return table.iloc[0:0]
    return t[t["_score"] == best].head(limit).drop(columns="_score")


def _product_card(f: Facts, rows: pd.DataFrame) -> Answer:
    parts, recs = [], []
    prof = f.month.by_product.set_index("sku") if not f.month.by_product.empty else pd.DataFrame()
    for _, r in rows.iterrows():
        fc = f.plan.forecasts.get(r["sku"])
        exp = fc.total(30) if fc else 0
        line = (
            f"**{r['name']}** — {int(r['on_hand'])} in stock"
            + (f" (+{int(r['on_order'])} on order)" if r["on_order"] else "")
            + f", selling about {r['avg_daily_demand']:.1f}/day; expect ~{exp:.0f} sales in the next 30 days. "
            + r["reason"]
        )
        if r["order_qty"]:
            line += f" Suggested order: **{int(r['order_qty'])}** from {r['supplier'] or 'your supplier'}."
        if r["sku"] in prof.index:
            p = prof.loc[r["sku"]]
            line += f" Last 30 days: {int(p['quantity'])} sold, net profit {m(p['net_profit'])}."
        parts.append(line)
        recs.append(r[["sku", "name", "status", "on_hand", "on_order", "forecast_30", "order_qty", "days_of_cover"]])
    return Answer("\n\n".join(parts), "product", pd.DataFrame(recs))


def answer_offline(f: Facts, question: str) -> Answer:
    intent = detect_intent(question)
    matched = match_products(question, f.plan.table)
    if (
        not matched.empty
        and intent in ("summary", "general", "forecast", "stockout", "reorder", "best", "profit")
        and (intent != "reorder" or len(matched) <= 3)
    ):
        if intent not in ("best", "profit") or len(matched) == 1:
            return _product_card(f, matched)

    if intent == "reorder":
        t = f.reorder
        if t.empty:
            return Answer("Nothing needs reordering right now — stock covers expected sales until your next order.", intent)
        lines = [f"Reorder **{len(t)} products** this week (about {m(t['order_value'].sum())} at cost):"]
        for _, r in t.head(10).iterrows():
            urgent = " — urgent" if r["status"] in ("out_of_stock", "reorder_now") else ""
            lines.append(f"- {r['name']}: **{int(r['order_qty'])}** from {r['supplier'] or 'no supplier set'}{urgent}")
        lines.append("\nYou can turn these into purchase orders on the Reorder page.")
        return Answer(
            "\n".join(lines), intent, t[["name", "supplier", "status", "on_hand", "order_qty", "order_value", "stockout_in_days"]]
        )
    if intent == "stockout":
        t = f.plan.table
        t = t[t["status"].isin(["out_of_stock", "reorder_now", "reorder_soon"])].sort_values(
            "stockout_in_days", na_position="last"
        )
        if t.empty:
            return Answer("Nothing is at risk of running out before your next order.", intent)
        lines = []
        for _, r in t.head(8).iterrows():
            if r["status"] == "out_of_stock":
                lines.append(f"- **{r['name']}** is already out of stock.")
            else:
                d = None if pd.isna(r["stockout_in_days"]) else int(r["stockout_in_days"])
                lt = int(r["lead_time_days"])
                warn = " ⚠️ before a new order could arrive" if d is not None and d < lt else ""
                lines.append(f"- **{r['name']}**: about {d} days left (supplier needs {lt}){warn}.")
        return Answer(
            "These will run out soonest:\n" + "\n".join(lines),
            intent,
            t[["name", "status", "on_hand", "stockout_in_days", "lead_time_days", "order_qty"]],
        )
    if intent == "cash":
        al = [a for a in f.alerts if a.kind in ("dead_stock", "overstock", "slow_mover")]
        if not al:
            return Answer("No overstock or dead stock — your cash isn't stuck on the shelves.", intent)
        total = f.inventory["excess_value"] + f.inventory["dead_stock_value"]
        lines = [f"About **{m(total)}** is tied up in stock you don't need soon:"]
        lines += [f"- {a.title}: {a.message} → {a.action}" for a in al[:8]]
        return Answer(
            "\n".join(lines), intent, pd.DataFrame([{"product": a.name, "issue": a.kind, "cash": a.money_at_stake} for a in al])
        )
    if intent == "losing":
        bp = f.month.by_product
        bad = bp[bp["net_profit"] < 0] if not bp.empty else bp
        if bad.empty:
            return Answer("No product lost money in the last 30 days. 🎉", intent)
        lines = ["These lost money in the last 30 days (after cost, fees, shipping and ads):"]
        for _, r in bad.sort_values("net_profit").iterrows():
            lines.append(
                f"- **{r['name']}**: {m(r['net_profit'])} on {m(r['net_revenue'])} revenue "
                f"(ads {m(r['ads'])}, fees {m(r['fees'])}, shipping {m(r['shipping'])})"
            )
        lines.append("\nFixes: raise the price, cut its ads, or sell it only in bundles.")
        return Answer(
            "\n".join(lines), intent, bad[["name", "quantity", "net_revenue", "cogs", "fees", "shipping", "ads", "net_profit"]]
        )
    if intent == "best":
        bp = f.month.by_product
        if bp.empty:
            return Answer("No sales in the last 30 days.", intent)
        units = bp.sort_values("quantity", ascending=False).head(5)
        prof = bp.head(5)
        text = (
            "**Most units (30 days):** "
            + ", ".join(f"{r['name']} ({int(r['quantity'])})" for _, r in units.iterrows())
            + "\n\n**Most profit (30 days):** "
            + ", ".join(f"{r['name']} ({m(r['net_profit'])})" for _, r in prof.iterrows())
        )
        return Answer(text, intent, bp[["name", "quantity", "net_revenue", "net_profit", "margin_pct"]].head(10))
    if intent == "profit":
        w, mo = f.week.summary, f.month.summary
        text = (
            f"**Last 7 days:** {m(w['net_revenue'])} revenue, **{m(w['net_profit'])} profit** "
            f"({w['net_margin_pct']:.0f}% margin){_chg(w['net_profit'], (f.week.previous or {}).get('net_profit'))}.\n\n"
            f"**Last 30 days:** {m(mo['net_revenue'])} revenue, **{m(mo['net_profit'])} profit**. Where the money "
            f"went: product cost {m(mo['cogs'])}, fees {m(mo['fees'])}, shipping {m(mo['shipping'])}, "
            f"ads {m(mo['ads'])}, discounts {m(mo.get('discounts', 0))}."
        )
        return Answer(
            text,
            intent,
            pd.DataFrame([{"period": "7 days", **w}, {"period": "30 days", **mo}])[
                ["period", "orders", "net_revenue", "cogs", "fees", "shipping", "ads", "net_profit", "net_margin_pct"]
            ],
        )
    if intent == "forecast":
        t = f.plan.table.sort_values("forecast_30", ascending=False)
        total = t["forecast_30"].sum()
        lines = [f"Over the next 30 days I expect about **{total:,.0f} units** to sell. Biggest:"]
        lines += [f"- {r['name']}: ~{r['forecast_30']:,.0f} (you have {int(r['on_hand'])})" for _, r in t.head(6).iterrows()]
        return Answer("\n".join(lines), intent, t[["name", "forecast_30", "on_hand", "on_order", "method"]])
    if intent == "suppliers":
        if not f.open_pos:
            return Answer("No open purchase orders. Create drafts from the Reorder page.", intent)
        lines = ["Open purchase orders:"]
        for p in f.open_pos:
            due = f", due {p['expected']:%b %d}" if p["expected"] else ""
            lines.append(f"- {p['number']} · {p['supplier']} · {p['status']} · {p['units']} units · {m(p['value'])}{due}")
        return Answer("\n".join(lines), intent, pd.DataFrame(f.open_pos))
    return Answer(weekly_summary_offline(f), "summary" if intent == "summary" else "general")


def ask(
    session: Session, question: str, history: list[dict] | None = None, llm: LLM | None = None, facts: Facts | None = None
) -> Answer:
    f = facts or gather(session)
    base = answer_offline(f, question)
    base.suggestions = [s for s in SUGGESTIONS if s.lower() != question.lower()][:3]
    # Recognised questions get the exact computed answer — never rewritten by an LLM,
    # because small local models drop quantities and mislabel items. The LLM only handles
    # questions the rules don't recognise, grounded in the store summary + reorder list.
    if base.intent != "general":
        base.provider = "Calculated from your data"
        return base
    llm = llm or get_llm(f.settings)
    if llm.provider == "offline":
        return base
    data = base.text
    if not f.reorder.empty:
        data += "\n\nREORDER LIST (CSV):\n" + f.reorder[["name", "status", "on_hand", "order_qty", "supplier"]].head(15).to_csv(
            index=False
        )
    if base.table is not None and not base.table.empty:
        data += "\n\nTABLE (CSV):\n" + base.table.head(15).to_csv(index=False)
    data += f"\n\nStore: {f.settings.store_name}. Data up to {f.as_of:%B %d, %Y}. Currency: USD."
    msgs = [*(history or [])[-6:], {"role": "user", "content": f"QUESTION: {question}\n\nDATA:\n{data}"}]
    try:
        text = llm.complete(SYSTEM_PROMPT, msgs)
        if text:
            base.text, base.provider = text, llm.label
    except LLMError:
        base.provider = "Offline (AI unavailable)"
    return base
