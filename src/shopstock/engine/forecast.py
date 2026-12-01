"""Per-SKU demand forecasting.

Small stores have short, noisy, often intermittent sales histories, so the built-in model
is deliberately simple and explainable:

* ``seasonal``     – 15+ months of history: recent level (deseasonalised, exponentially
                     weighted) x yearly seasonal index (same period last year, smoothed and
                     shrunk toward 1 for low volume) x day-of-week factor.
* ``smoothed``     – 8 weeks to 15 months: exponentially weighted recent level x day-of-week.
* ``intermittent`` – slow sellers (sell on <30% of days): Croston / SBA rate.
* ``average``      – under 8 weeks of history: plain average.
* ``no-sales``     – nothing sold.

Optionally ``SSP_FORECAST_ENGINE=statsforecast`` uses AutoETS from Nixtla's statsforecast
(if installed) for SKUs with enough history.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

SEASONAL_MIN_DAYS = 456  # 365 + 84 (level window) + margin for the 28-day centred window
SMOOTHED_MIN_DAYS = 56
LEVEL_WINDOW_DAYS = 84
SEASON_WINDOW = 29  # centred window (days) used to measure seasonality
SI_MIN, SI_MAX = 0.2, 5.0


@dataclass
class Forecast:
    """Expected units per day for the next ``len(daily)`` days."""

    daily: np.ndarray
    sigma_daily: float
    method: str
    start: date
    history_days: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def horizon(self) -> int:
        return len(self.daily)

    def total(self, days: int, offset: int = 0) -> float:
        """Expected demand over ``days`` days starting ``offset`` days from now."""
        if days <= 0:
            return 0.0
        end = offset + days
        arr = self.daily
        if end > len(arr):
            tail = arr[-1] if len(arr) else 0.0
            arr = np.concatenate([arr, np.full(end - len(arr), tail)])
        return float(arr[offset:end].sum())

    def avg_daily(self, days: int = 30) -> float:
        return self.total(days) / days if days > 0 else 0.0

    def std_over(self, days: float) -> float:
        """Std-dev of total demand over ``days`` days (independent daily errors)."""
        return float(self.sigma_daily * math.sqrt(max(days, 0.0)))

    def series(self) -> pd.Series:
        idx = pd.date_range(self.start, periods=len(self.daily), freq="D")
        return pd.Series(self.daily, index=idx, name="forecast")


# ---------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------


def to_daily(
    sales: pd.DataFrame | pd.Series,
    start: date | pd.Timestamp | None = None,
    end: date | pd.Timestamp | None = None,
    date_col: str = "date",
    qty_col: str = "quantity",
) -> pd.Series:
    """Convert sales rows (or a dated series) to a zero-filled daily series of units."""
    if isinstance(sales, pd.DataFrame):
        if sales.empty:
            s = pd.Series(dtype=float)
        else:
            s = sales.groupby(pd.to_datetime(sales[date_col]).dt.normalize())[qty_col].sum()
    else:
        s = sales.copy()
        if len(s):
            s.index = pd.to_datetime(s.index).normalize()
            s = s.groupby(level=0).sum()
    s = s.astype(float)
    if start is None:
        start = s.index.min() if len(s) else pd.Timestamp.today().normalize()
    if end is None:
        end = s.index.max() if len(s) else pd.Timestamp(start)
    idx = pd.date_range(pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize(), freq="D")
    return s.reindex(idx, fill_value=0.0).clip(lower=0.0)


def _trim_leading_zeros(history: pd.Series) -> pd.Series:
    nz = np.flatnonzero(history.to_numpy() > 0)
    if len(nz) == 0:
        return history.iloc[0:0]
    return history.iloc[nz[0] :]


def _dow_factors(history: pd.Series) -> np.ndarray:
    """Day-of-week multipliers (Mon..Sun), mean 1, shrunk toward 1 for low volume."""
    recent = history.iloc[-112:]  # last 16 weeks
    units = recent.sum()
    if len(recent) < 28 or units < 20:
        return np.ones(7)
    by_dow = recent.groupby(recent.index.dayofweek).mean().reindex(range(7), fill_value=0.0).to_numpy()
    mean = by_dow.mean()
    if mean <= 0:
        return np.ones(7)
    raw = by_dow / mean
    weight = min(1.0, units / 400.0)  # trust weekday pattern only with enough volume
    f = 1.0 + weight * (raw - 1.0)
    f = np.clip(f, 0.3, 3.0)
    return f / f.mean()


class _YearlyIndex:
    """Seasonal index from the same calendar period in previous year(s)."""

    def __init__(self, history: pd.Series, as_of: pd.Timestamp):
        self.as_of = as_of
        smooth = history.rolling(SEASON_WINDOW, center=True, min_periods=SEASON_WINDOW // 2).mean()
        self.smooth = smooth
        self.history = history
        last_year = history.loc[as_of - pd.Timedelta(days=364) : as_of]
        self.year_rate = float(last_year.mean()) if len(last_year) else 0.0
        self.year_units = float(last_year.sum())
        # Shrink toward 1 when volume is low: 300+ units/year = full trust.
        self.weight = min(1.0, self.year_units / 300.0)

    def __call__(self, days: pd.DatetimeIndex) -> np.ndarray:
        if self.year_rate <= 0:
            return np.ones(len(days))
        out = []
        for lag in (364, 728):  # 52 / 104 weeks back keeps the weekday aligned
            ref = days - pd.Timedelta(days=lag)
            vals = self.smooth.reindex(ref).to_numpy(dtype=float)
            # rate of the matching year for that lag
            yr = self.history.loc[self.as_of - pd.Timedelta(days=lag) : self.as_of - pd.Timedelta(days=lag - 364)]
            rate = float(yr.mean()) if len(yr) > 300 else np.nan
            out.append(vals / rate if rate and rate > 0 else np.full(len(days), np.nan))
        stacked = np.vstack(out)
        with np.errstate(all="ignore"):
            raw = np.nanmean(stacked, axis=0)
        raw = np.where(np.isfinite(raw), raw, 1.0)
        si = 1.0 + self.weight * (raw - 1.0)
        return np.clip(si, SI_MIN, SI_MAX)


def _ewm_level(values: np.ndarray, alpha: float = 0.35) -> float:
    """Exponentially weighted level of weekly totals -> per-day rate."""
    if len(values) == 0:
        return 0.0
    n_weeks = len(values) // 7
    if n_weeks == 0:
        return float(values.mean())
    weeks = values[-n_weeks * 7 :].reshape(n_weeks, 7).sum(axis=1)
    level = weeks[0]
    for w in weeks[1:]:
        level = alpha * w + (1 - alpha) * level
    return float(level / 7.0)


def _croston_sba(values: np.ndarray, alpha: float = 0.1) -> float:
    nz = np.flatnonzero(values > 0)
    if len(nz) == 0:
        return 0.0
    if len(nz) == 1:
        return float(values[nz[0]] / max(len(values), 1))
    z = values[nz[0]]
    p = float(nz[0] + 1)
    last = nz[0]
    for i in nz[1:]:
        z = alpha * values[i] + (1 - alpha) * z
        p = alpha * (i - last) + (1 - alpha) * p
        last = i
    return float((1 - alpha / 2) * z / p)


# ---------------------------------------------------------------------------------------------
# main entry point
# ---------------------------------------------------------------------------------------------


def forecast_demand(
    history: pd.Series,
    horizon: int = 180,
    as_of: date | pd.Timestamp | None = None,
    engine: str = "auto",
) -> Forecast:
    """Forecast daily demand for ``horizon`` days after ``as_of``.

    ``history`` is a daily series of units sold (use :func:`to_daily`). Days after ``as_of``
    are ignored; missing days count as zero sales.
    """
    as_of = (
        pd.Timestamp(as_of).normalize()
        if as_of is not None
        else (pd.Timestamp(history.index.max()).normalize() if len(history) else pd.Timestamp.today().normalize())
    )
    if len(history):
        history = to_daily(history, start=min(history.index.min(), as_of), end=as_of)
        history = history.loc[:as_of]
    start = (as_of + pd.Timedelta(days=1)).date()
    future = pd.date_range(start, periods=horizon, freq="D")

    active = _trim_leading_zeros(history)
    n = len(active)
    if n == 0 or active.sum() <= 0:
        return Forecast(np.zeros(horizon), 0.0, "no-sales", start, 0)

    values = active.to_numpy(dtype=float)
    last365 = values[-365:]
    sell_day_share = float((last365 > 0).mean())
    units_365 = float(last365.sum())

    # Item stopped selling: a long gap compared with how often it used to sell.
    sale_days = np.flatnonzero(values > 0)
    gap = n - 1 - int(sale_days[-1])
    avg_interval = n / max(len(sale_days), 1)
    if gap > 60 and gap > 3 * avg_interval:
        rate = float(values[-90:].mean())
        return Forecast(
            np.full(horizon, rate), math.sqrt(rate), "no-recent-sales", start, n, [f"No sales in the last {gap} days."]
        )

    if engine == "statsforecast" and n >= SMOOTHED_MIN_DAYS:
        fc = _statsforecast(active, horizon, start)
        if fc is not None:
            return fc

    if n < SMOOTHED_MIN_DAYS:
        rate = float(values.mean())
        sigma = max(float(values.std(ddof=1)) if n > 1 else rate, math.sqrt(rate))
        return Forecast(
            np.full(horizon, rate), sigma, "average", start, n, ["Less than 8 weeks of sales — using a simple average."]
        )

    # Slow / intermittent sellers: Croston-SBA rate, no weekly/yearly pattern.
    if sell_day_share < 0.3 and units_365 < 200:
        rate = _croston_sba(values[-365:])
        window = values[-180:]
        sigma = max(float(window.std(ddof=1)), math.sqrt(rate)) if len(window) > 1 else math.sqrt(rate)
        return Forecast(
            np.full(horizon, rate),
            sigma,
            "intermittent",
            start,
            n,
            ["Sells on few days — using an intermittent-demand rate (Croston/SBA)."],
        )

    dow = _dow_factors(active)
    dow_hist = dow[active.index.dayofweek]
    dow_future = dow[future.dayofweek]

    notes: list[str] = []
    if n >= SEASONAL_MIN_DAYS:
        yearly = _YearlyIndex(active, as_of)
        si_hist = yearly(active.index[-LEVEL_WINDOW_DAYS:])
        si_future = yearly(future)
        method = "seasonal"
        notes.append("Uses last year's seasonal pattern plus your recent sales level.")
    else:
        si_hist = np.ones(LEVEL_WINDOW_DAYS if n >= LEVEL_WINDOW_DAYS else n)
        si_future = np.ones(horizon)
        method = "smoothed"
        notes.append("Less than 15 months of history — no yearly seasonality yet.")

    recent = values[-LEVEL_WINDOW_DAYS:]
    deseason = recent / (si_hist[-len(recent) :] * dow_hist[-len(recent) :])
    level = _ewm_level(deseason)

    daily = np.clip(level * si_future * dow_future, 0.0, None)

    fitted = level * si_hist[-len(recent) :] * dow_hist[-len(recent) :]
    resid = recent - fitted
    sigma = float(np.sqrt(np.mean(resid**2))) if len(resid) > 1 else 0.0
    sigma = max(sigma, math.sqrt(max(level, 0.0)))  # Poisson floor
    return Forecast(daily, sigma, method, start, n, notes)


def _statsforecast(history: pd.Series, horizon: int, start: date) -> Forecast | None:
    try:
        from statsforecast import StatsForecast
        from statsforecast.models import AutoETS
    except ImportError:  # pragma: no cover - optional dependency
        return None
    df = pd.DataFrame({"unique_id": "sku", "ds": history.index, "y": history.to_numpy(dtype=float)})
    sf = StatsForecast(models=[AutoETS(season_length=7)], freq="D")
    out = sf.forecast(df=df, h=horizon, level=[80])
    mean = np.clip(out["AutoETS"].to_numpy(dtype=float), 0, None)
    hi = out["AutoETS-hi-80"].to_numpy(dtype=float)
    sigma = float(np.nanmean((hi - out["AutoETS"].to_numpy()) / 1.2816 / np.sqrt(np.arange(1, horizon + 1))))
    return Forecast(mean, max(sigma, 0.0), "statsforecast-ets", start, len(history))


# ---------------------------------------------------------------------------------------------
# accuracy check
# ---------------------------------------------------------------------------------------------


def backtest(history: pd.Series, holdout_days: int = 28, engine: str = "auto") -> dict[str, float | str]:
    """Hold out the last ``holdout_days`` and compare forecast vs actual (and vs a naive guess).

    WAPE = sum(|actual - forecast|) / sum(actual) on the *total* over the holdout window is what
    matters for reordering, so we report both daily WAPE and total error %.
    """
    history = to_daily(history)
    if len(history) <= holdout_days + SMOOTHED_MIN_DAYS:
        return {"method": "n/a", "wape": float("nan"), "total_error_pct": float("nan"), "naive_total_error_pct": float("nan")}
    train = history.iloc[:-holdout_days]
    test = history.iloc[-holdout_days:].to_numpy(dtype=float)
    fc = forecast_demand(train, horizon=holdout_days, engine=engine)
    pred = fc.daily[:holdout_days]
    actual_total = test.sum()
    naive = train.iloc[-holdout_days:].mean() * holdout_days
    if actual_total <= 0:
        return {"method": fc.method, "wape": float("nan"), "total_error_pct": float("nan"), "naive_total_error_pct": float("nan")}
    return {
        "method": fc.method,
        "wape": float(np.abs(test - pred).sum() / actual_total),
        "total_error_pct": float(abs(pred.sum() - actual_total) / actual_total * 100),
        "naive_total_error_pct": float(abs(naive - actual_total) / actual_total * 100),
    }
