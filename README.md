# 📦 shop-stock-pilot

**Free, open-source inventory + true-profit copilot for small online stores** — Shopify, WooCommerce and Etsy.

It tells a non-technical store owner, in plain English: **what to reorder, how much, when — and which products actually make money** after fees, shipping, discounts and ads. Runs on your own computer. Your data never leaves it.

[![CI](https://github.com/Nishviprp/shop-stock-pilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Nishviprp/shop-stock-pilot/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

![Demo](docs/demo.gif)

---

## The problem

Small online stores run on gut feel and spreadsheets:

- **Stockouts lose sales** — the bestseller sells out the week before the holidays, and the supplier needs 3 weeks.
- **Overstock eats cash** — money sits on shelves as summer scents in December and products nobody buys anymore.
- **Revenue isn't profit** — payment fees, Etsy fees, free shipping, discount codes and ads quietly turn "popular" products into losers.
- **Tools are expensive** — inventory planning and profit apps are paid monthly subscriptions, often stacked on top of each other.

In a Katana survey, 98% of Shopify SMBs said they struggle to align inventory with demand. `shop-stock-pilot` is a free, private alternative built on standard supply-chain math.

## What you get

| | |
|---|---|
| 🛒 **Reorder list** | What to order, how much, from which supplier — rounded to MOQ and case pack, with the reason in plain words |
| 📈 **Demand forecast per SKU** | Seasonality-aware (last year's pattern + recent level + weekday pattern), slow-seller method for intermittent items, 80% range |
| 🚨 **Alerts** | Out of stock · will run out before restock arrives · overstock · dead stock · slow movers · products losing money — ranked by $ at stake |
| 💰 **True profit per product** | Price − COGS − discounts − refunds − payment/platform fees − net shipping − ad spend |
| 🚚 **Suppliers + purchase orders** | Lead times, MOQ, case packs, minimum order value → one draft PO per supplier as **PDF + email text**; sent/received updates stock |
| 📊 **Dashboard** | KPIs vs previous period, inventory value, cash tied up in stock, best/worst products, forecast and projected-stock charts, profit waterfall |
| 🤖 **Ask Stock Pilot** | Weekly plain-English summary + chat: *"what should I reorder this week?"*, *"which products lose money?"* — works offline, better with free local AI |
| 🔌 **Your data in** | Shopify / WooCommerce API sync, or CSV exports from Shopify, WooCommerce, Etsy, and simple templates |
| 🧰 **For developers** | REST API (FastAPI) with OpenAPI docs, CLI, SQLite or Postgres, Docker Compose |

<table>
<tr><td><img src="docs/screenshot-reorder.png" alt="Reorder list"></td><td><img src="docs/screenshot-forecast.png" alt="Forecast"></td></tr>
<tr><td><img src="docs/screenshot-profit.png" alt="Profit waterfall"></td><td><img src="docs/screenshot-assistant.png" alt="Ask Stock Pilot"></td></tr>
</table>

## Quickstart

### Option 1 — one click (Windows / macOS / Linux)

1. Install **Python 3.10+** from [python.org](https://www.python.org/downloads/) (Windows: tick *"Add python.exe to PATH"*).
2. [Download this repo as ZIP](https://github.com/Nishviprp/shop-stock-pilot/archive/refs/heads/main.zip) and unzip it.
3. Double-click **`Start-Shop-Stock-Pilot.bat`** (Windows) or run **`bash start.sh`** (macOS/Linux).
4. Your browser opens at **http://localhost:8501** → click **Load the demo store** to explore, or **Add my data**.

The first start takes 1–3 minutes to install; after that it opens in seconds.

### Option 2 — Docker

```bash
git clone https://github.com/Nishviprp/shop-stock-pilot.git
cd shop-stock-pilot
cp .env.example .env              # optional: store keys, AI keys, email
docker compose up -d              # dashboard → http://localhost:8501, API → http://localhost:8000/docs

# optional free local AI for nicer summaries/chat
docker compose --profile ollama up -d
docker compose exec ollama ollama pull llama3.2:3b
```

### Option 3 — Python / CLI

```bash
pip install -e .
ssp demo                          # load the sample store
ssp plan                          # what to reorder
ssp alerts                        # what needs attention
ssp profit --days 30              # true profit per product
ssp po                            # draft purchase orders → exports/purchase_orders/*.pdf
ssp summary                       # weekly plain-English summary (--email to send it)
ssp ask "what will run out soon?"
ssp backtest                      # forecast accuracy on your own history
ssp dashboard                     # open the dashboard
ssp api                           # REST API → http://localhost:8000/docs
```

## Bring your own data

**CSV exports** (Dashboard → *Data & settings* → *Import CSV*, or `ssp import file1.csv file2.csv`) — the type is detected automatically and re-importing never creates duplicates:

| Platform | What to export |
|---|---|
| Shopify | Orders → Export · Products → Export (stock + *Cost per item*) · Products → Inventory → Export |
| WooCommerce | An orders export with one row per item (e.g. an *Order Export* plugin) · Products → Export |
| Etsy | Shop Manager → Settings → Options → Download Data → *Order Items* |
| Anything else | Templates in [`sample_data/`](sample_data): orders, suppliers, stock levels, ad spend |

**API sync** (read-only keys in `.env`, then *Data & settings* → *Connect store*, or `ssp sync shopify`):

- **Shopify** — Settings → Apps → Develop apps → create an app with scopes `read_orders`, `read_all_orders`, `read_products`, `read_inventory` → install → copy the Admin API token to `SHOPIFY_ACCESS_TOKEN`, store domain to `SHOPIFY_STORE`.
- **WooCommerce** — WooCommerce → Settings → Advanced → REST API → *Add key* with **Read** permission → `WOO_URL`, `WOO_CONSUMER_KEY`, `WOO_CONSUMER_SECRET`.

Then add **suppliers** (lead time, MOQ, case pack) on the *Suppliers & POs* page — reorder quantities update instantly.

## How the math works

Everything is explainable — no black box.

- **Forecast** — for each SKU: with 15+ months of history, *recent deseasonalised level × last year's seasonal index × weekday factor* (seasonality is shrunk toward flat for low-volume items). Shorter histories use an exponentially weighted level; slow sellers use **Croston/SBA**; items that stopped selling drop to zero. Optional Nixtla **statsforecast** AutoETS (`pip install ".[forecast]"`, `SSP_FORECAST_ENGINE=statsforecast`).
- **Safety stock** = `z × √(LT × σd² + d² × σLT²)` — covers demand *and* supplier-delay surprises at your service level (default 95%).
- **Reorder point** = expected demand during lead time + safety stock.
- **Order quantity** = demand over (lead time + review period) + safety stock − (on hand + on order), rounded up to MOQ and case pack.
- **Profit** — order-level discounts, refunds and fees are split across lines by revenue; shipping by units; store-wide ads by revenue, SKU-tagged ads to that SKU. Real fees from your exports win over the fee model (Shopify Payments 2.9% + 30¢; Etsy 6.5% + 3% + 25¢ + 20¢ listing; all configurable).

**Accuracy check (demo store, last 28 days held out):** median error on each SKU's 28-day total was **20%**, vs **46%** for "same as the last 28 days". The demo data is simulated — run `ssp backtest` on your own data; results vary by store.

## AI — optional and private

Common questions (reorder, run out, losing money, cash stuck, profit, forecast, suppliers, a product) always get the **exact computed answer** — never rewritten by an LLM, because small local models drop quantities and mislabel items. The LLM only answers free-form questions the rules don't recognise (grounded in your summary + reorder list) and adds a short, number-free opening line to the weekly summary. Every chat answer shows the data behind it.

| `SSP_LLM_PROVIDER` | Cost | Notes |
|---|---|---|
| `offline` | free | Built-in rules. Always available. |
| `ollama` | free | Local AI via [Ollama](https://ollama.com). On CPU-only PCs use a small non-thinking model like `llama3.2:3b`. |
| `openai` / `anthropic` | pay-per-use | Set `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`. |
| `auto` (default) | — | Claude key → OpenAI key → running Ollama → offline. |

**Weekly email:** set the `SMTP_*` and `SSP_OWNER_EMAIL` values in `.env`, then schedule `ssp summary --email` (Windows Task Scheduler or `cron`, e.g. `0 8 * * MON`).

## Configuration

All settings live in [`.env.example`](.env.example); the policy ones (service level, review period, overstock/dead-stock days, fees) can also be changed in the dashboard. Set `SSP_API_KEY` to require an `X-API-Key` header on the REST API. Use Postgres with `SSP_DATABASE_URL=postgresql://user:pass@host:5432/db`.

## Project layout

```
src/shopstock/
  engine/        forecast.py · inventory.py (safety stock, ROP, qty) · profit.py · alerts.py
  importers/     CSV import + column mapping (Shopify, WooCommerce, Etsy, templates)
  connectors/    shopify.py (Admin GraphQL) · woocommerce.py (REST v3)
  ai/            llm.py (Ollama/OpenAI/Claude/offline) · assistant.py (summary + chat)
  planner.py · analytics.py · purchase_orders.py · demo.py · api.py · cli.py
dashboard/app.py   Streamlit dashboard
tests/             113 tests: forecast + reorder math, profit, importers, connectors (mocked), API, AI, dashboard
```

## Roadmap

- [x] v0.1.0 — CSV + Shopify/WooCommerce import, seasonal forecast, reorder plan, alerts, true profit, POs (PDF/email), dashboard, API, weekly summary + chat, Docker, one-click launcher
- [ ] Etsy API sync · Amazon / TikTok Shop CSVs
- [ ] Stock history to correct forecasts for days you were out of stock
- [ ] Multi-location stock and transfers
- [ ] Bundles / kits (sell one, deduct components)
- [ ] Scheduled weekly email inside Docker · Slack / WhatsApp summary
- [ ] Multi-currency, multi-store, user logins for hosted mode
- [ ] Agent skill / MCP server so Claude Code and other agents can query your stock

Ideas and PRs welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE) — free for personal and commercial use.
