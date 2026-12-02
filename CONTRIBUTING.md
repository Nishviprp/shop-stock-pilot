# Contributing

Thanks for helping small stores! Issues and PRs are welcome.

```bash
git clone https://github.com/Nishviprp/shop-stock-pilot.git
cd shop-stock-pilot
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
ssp demo && ssp dashboard
pytest && ruff check src tests dashboard
```

Good first contributions:

- **A new CSV format** — add column aliases in `src/shopstock/importers/columns.py`, a small sample file in `sample_data/`, and a test in `tests/test_csv_import.py`.
- **A new fee profile** (Amazon, TikTok Shop, PayPal…) — `src/shopstock/engine/profit.py`.
- **Forecast improvements** — keep them explainable and prove them with `ssp backtest` / `tests/test_forecast.py`.

Please keep the UI wording plain-English for non-technical store owners, and never send store data anywhere without the user opting in.
