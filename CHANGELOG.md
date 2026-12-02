# Changelog

## v0.1.1 — 2026-12-02

- Ask Stock Pilot: recognised questions now always show the exact calculated answer; the LLM no longer rewrites them
  (tested with llama3.2:3b on Windows — it dropped order quantities and called every item "out of stock").
  The LLM now only answers unrecognised questions, and only adds a short number-free intro to the weekly summary.
- Demo store: slow sellers no longer start at 0 stock by chance (stock was based on only 3 weeks of sales).
- Windows launcher verified on a real PC.

## v0.1.0 — 2026-12-02

First release.

- Import: Shopify, WooCommerce and Etsy CSV exports + templates (orders, products, inventory, suppliers, ad spend); idempotent
- Sync: Shopify Admin GraphQL and WooCommerce REST v3 (read-only, incremental)
- Forecast per SKU: seasonal / smoothed / intermittent (Croston-SBA) / stopped-selling detection; optional statsforecast AutoETS; `ssp backtest`
- Reorder plan: safety stock (demand + lead-time variability), reorder point, order-up-to quantity with MOQ, case pack and minimum order value
- Alerts: stockout, stockout risk before restock, overstock, dead stock, slow movers, products losing money
- True profit per product: COGS, discounts, refunds, Shopify/Woo/Etsy fee profiles, net shipping, ad spend
- Purchase orders: drafts per supplier, PDF, email text, SMTP sending, sent/received/cancel updates stock
- Streamlit dashboard (8 pages), FastAPI REST API with optional API key, CLI (`ssp`)
- Ask Stock Pilot: weekly summary + chat, offline rules or Ollama / OpenAI / Claude, grounded in real numbers
- Demo store "Pine & Pour Candle Co." (2 years, 24 SKUs, 3 suppliers)
- Docker Compose (+ Ollama and Postgres profiles), one-click launchers for Windows and macOS/Linux
- 113 tests, CI on Python 3.10 and 3.12 + Docker smoke test
