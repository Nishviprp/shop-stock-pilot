# 📦 shop-stock-pilot

**Free, open-source inventory + true-profit copilot for small online stores** (Shopify, WooCommerce, Etsy).
Tells a non-technical store owner, in plain English, *what to reorder, how much, and which products actually make money.*

> 🚧 Work in progress — building in public, phase by phase. Full docs arrive with v0.1.0.

## Why
- 98% of small Shopify merchants struggle to keep inventory aligned with demand (Katana survey).
- Stockouts lose sales; overstock ties up cash the owner needs elsewhere.
- Revenue isn't profit: fees, shipping, discounts and ads eat margins product by product.
- Paid inventory apps add up fast. This one is free, runs on your own computer, and keeps your data private.

## What works today (Phases 1–4)
- **CSV import** — Shopify orders/products/inventory exports, WooCommerce and Etsy order exports, simple templates (`sample_data/`)
- **Demand forecast per SKU** — seasonality-aware (last year's pattern + recent level + weekday pattern), Croston for slow sellers
- **Reorder math** — safety stock, reorder point, order quantity rounded to supplier MOQ / case pack, days of cover, stockout date
- **Demo store** — "Pine & Pour Candle Co.", 2 years of seasonal sales, 24 products, 3 suppliers
- **Forecast backtest** on your own data (`ssp backtest`)
- **Store sync** — Shopify (Admin GraphQL) and WooCommerce (REST API), read-only keys, incremental
- **True profit per product** — price − COGS − discounts − refunds − payment/platform fees (Shopify, Woo, Etsy fee profiles) − net shipping − ad spend
- **Alerts** — out of stock, will run out before restock arrives, overstock, dead stock, slow movers, products losing money — ranked by $ at stake
- **Dashboard** (Streamlit) — overview KPIs vs previous period, alerts, revenue/profit trend, best/worst products, reorder list, forecast + projected-stock charts, profit waterfall, inventory health, supplier editor, purchase orders, CSV upload, store sync, settings
- **Ask Stock Pilot** — weekly plain-English summary (download or email) + chat: *"what should I reorder this week?"*, *"which products lose money?"*, *"how many Balsam Fir do I have?"*. Works offline with built-in rules; uses free local AI (Ollama) or an OpenAI/Claude key when available. Answers are built from your real numbers and show the data behind them
- **REST API** (FastAPI) — summary, plan, alerts, profit, forecast, import, sync, purchase orders (PDF/email), settings; optional `SSP_API_KEY`
- **Suppliers + draft purchase orders** — one PO per supplier, MOQ/case pack/minimum order value checks, PDF + ready-to-send email text, sent → received updates stock

```bash
pip install -e .
ssp demo          # load the sample store
ssp plan          # what to reorder this week
ssp backtest      # how accurate the forecast is on your history
ssp import orders_export.csv products_export.csv
ssp sync shopify  # or: ssp sync woocommerce  (keys in .env)
ssp profit --days 30
ssp alerts
ssp po            # draft purchase orders → exports/purchase_orders/
ssp summary       # weekly summary (add --email to send it)
ssp ask "what will run out soon?"
ssp dashboard     # open the dashboard → http://localhost:8501
ssp api           # REST API → http://localhost:8000/docs
```

## Roadmap
- [x] Phase 1 — core: import, forecast, reorder math, tests, CI
- [x] Phase 2 — Shopify/WooCommerce API sync, true profit per product, alerts, suppliers + draft purchase orders (PDF + email)
- [x] Phase 3 — dashboard (Streamlit) + REST API (FastAPI)
- [x] Phase 4 — weekly plain-English summary + chat ("what should I reorder this week?") with free local AI (Ollama)
- [ ] Phase 5 — Docker Compose, one-click launcher, v0.1.0

## License
MIT
