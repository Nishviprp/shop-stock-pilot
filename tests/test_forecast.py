"""Forecast behaviour on synthetic series with known answers."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from shopstock.engine.forecast import backtest, forecast_demand, to_daily


def series(values, end="2026-12-01") -> pd.Series:
    idx = pd.date_range(end=end, periods=len(values), freq="D")
    return pd.Series(np.asarray(values, dtype=float), index=idx)


def seasonal_series(days=760, base=5.0, amp=3.0, seed=1, end="2026-12-01"):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(end=end, periods=days, freq="D")
    lam = base * (1 + amp * np.exp(-((idx.dayofyear.to_numpy() - 340) ** 2) / (2 * 30**2)))
    return pd.Series(rng.poisson(lam).astype(float), index=idx), lam


def test_to_daily_fills_gaps():
    df = pd.DataFrame({"date": ["2026-01-01", "2026-01-01", "2026-01-04"], "quantity": [2, 1, 5]})
    s = to_daily(df)
    assert list(s.values) == [3, 0, 0, 5]
    s2 = to_daily(df, end="2026-01-06")
    assert len(s2) == 6 and s2.iloc[-1] == 0


def test_no_sales():
    fc = forecast_demand(series(np.zeros(100)), horizon=30)
    assert fc.method == "no-sales" and fc.total(30) == 0


def test_empty_history():
    fc = forecast_demand(pd.Series(dtype=float), horizon=10, as_of="2026-12-01")
    assert fc.method == "no-sales" and fc.horizon == 10


def test_short_history_uses_average():
    fc = forecast_demand(series([2, 4, 3, 3, 2, 4, 3] * 4), horizon=14)
    assert fc.method == "average"
    assert fc.avg_daily(14) == pytest.approx(3.0)


def test_constant_demand_recovers_rate():
    rng = np.random.default_rng(0)
    fc = forecast_demand(series(rng.poisson(8, 200)), horizon=60)
    assert fc.method == "smoothed"
    assert fc.avg_daily(28) == pytest.approx(8, rel=0.12)
    assert fc.sigma_daily == pytest.approx(np.sqrt(8), rel=0.3)


def test_level_follows_recent_change():
    rng = np.random.default_rng(3)
    vals = np.concatenate([rng.poisson(2, 150), rng.poisson(10, 60)])
    fc = forecast_demand(series(vals), horizon=30)
    assert 7 < fc.avg_daily(30) < 12


def test_yearly_seasonality_is_detected():
    s, lam = seasonal_series(end="2026-10-15")  # forecast into the December peak
    fc = forecast_demand(s, horizon=75)
    assert fc.method == "seasonal"
    true_peak = 5.0 * (1 + 3.0)  # ~20/day around day 340 (early Dec)
    peak_fc = fc.series().loc["2026-12-01":"2026-12-10"].mean()
    assert peak_fc == pytest.approx(true_peak, rel=0.25)
    # true ratio between early Dec and mid Oct is ~2.1x
    assert peak_fc > 1.8 * fc.series().loc["2026-10-16":"2026-10-25"].mean()


def test_seasonal_beats_naive_in_backtest():
    s, _ = seasonal_series(end="2026-12-05", seed=7)
    r = backtest(s, holdout_days=28)
    assert r["method"] == "seasonal"
    assert r["total_error_pct"] < r["naive_total_error_pct"]
    assert r["total_error_pct"] < 20


def test_intermittent_demand_uses_croston():
    rng = np.random.default_rng(5)
    vals = (rng.random(300) < 0.1) * rng.integers(1, 4, 300)
    fc = forecast_demand(series(vals), horizon=30)
    assert fc.method == "intermittent"
    true_rate = vals[-365:].mean()
    assert fc.avg_daily(30) == pytest.approx(true_rate, rel=0.5)


def test_stopped_selling_goes_to_zero():
    rng = np.random.default_rng(2)
    vals = np.concatenate([rng.poisson(3, 200), np.zeros(120)])
    fc = forecast_demand(series(vals), horizon=30)
    assert fc.method == "no-recent-sales"
    assert fc.total(30) == 0


def test_weekday_pattern_is_learned():
    idx = pd.date_range(end="2026-12-01", periods=210, freq="D")
    rng = np.random.default_rng(9)
    lam = np.where(idx.dayofweek < 5, 4.0, 12.0)  # weekends 3x
    s = pd.Series(rng.poisson(lam).astype(float), index=idx)
    f = forecast_demand(s, horizon=14).series()
    assert f[f.index.dayofweek >= 5].mean() > 2 * f[f.index.dayofweek < 5].mean()


def test_forecast_never_negative_and_ignores_future_rows():
    s = series(np.r_[np.full(100, 5.0), np.full(10, 1000.0)])
    fc = forecast_demand(s, horizon=30, as_of=s.index[99])
    assert (fc.daily >= 0).all()
    assert fc.avg_daily(30) < 10


def test_total_extends_past_horizon():
    fc = forecast_demand(series(np.full(70, 2.0)), horizon=10)
    assert fc.total(20) == pytest.approx(40, rel=0.05)
