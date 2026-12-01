"""Settings read from environment variables (and a local .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(float(_env(name, str(default))))
    except ValueError:
        return default


@dataclass
class Settings:
    database_url: str = field(default_factory=lambda: _env("SSP_DATABASE_URL", "sqlite:///data/shopstock.db"))
    currency: str = field(default_factory=lambda: _env("SSP_CURRENCY", "USD"))
    store_name: str = field(default_factory=lambda: _env("SSP_STORE_NAME", "My Store"))

    # Inventory policy defaults (can be overridden per supplier / per SKU)
    service_level: float = field(default_factory=lambda: _float("SSP_SERVICE_LEVEL", 0.95))
    review_period_days: int = field(default_factory=lambda: _int("SSP_REVIEW_PERIOD_DAYS", 14))
    default_lead_time_days: int = field(default_factory=lambda: _int("SSP_DEFAULT_LEAD_TIME_DAYS", 14))
    history_days: int = field(default_factory=lambda: _int("SSP_HISTORY_DAYS", 730))
    overstock_days: int = field(default_factory=lambda: _int("SSP_OVERSTOCK_DAYS", 120))
    dead_stock_days: int = field(default_factory=lambda: _int("SSP_DEAD_STOCK_DAYS", 90))
    forecast_engine: str = field(default_factory=lambda: _env("SSP_FORECAST_ENGINE", "auto"))

    # Fees (US defaults; Shopify Payments Basic online rate)
    payment_fee_pct: float = field(default_factory=lambda: _float("SSP_PAYMENT_FEE_PCT", 2.9))
    payment_fee_fixed: float = field(default_factory=lambda: _float("SSP_PAYMENT_FEE_FIXED", 0.30))
    platform_fee_pct: float = field(default_factory=lambda: _float("SSP_PLATFORM_FEE_PCT", 0.0))
    default_shipping_cost: float = field(default_factory=lambda: _float("SSP_DEFAULT_SHIPPING_COST", 0.0))

    # Store connectors
    shopify_store: str = field(default_factory=lambda: _env("SHOPIFY_STORE"))
    shopify_token: str = field(default_factory=lambda: _env("SHOPIFY_ACCESS_TOKEN"))
    woo_url: str = field(default_factory=lambda: _env("WOO_URL"))
    woo_key: str = field(default_factory=lambda: _env("WOO_CONSUMER_KEY"))
    woo_secret: str = field(default_factory=lambda: _env("WOO_CONSUMER_SECRET"))

    # AI
    llm_provider: str = field(default_factory=lambda: _env("SSP_LLM_PROVIDER", "auto"))
    ollama_url: str = field(default_factory=lambda: _env("OLLAMA_URL", "http://localhost:11434"))
    ollama_model: str = field(default_factory=lambda: _env("OLLAMA_MODEL", "llama3.2:3b"))
    openai_api_key: str = field(default_factory=lambda: _env("OPENAI_API_KEY"))
    openai_model: str = field(default_factory=lambda: _env("OPENAI_MODEL", "gpt-4o-mini"))
    anthropic_api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    anthropic_model: str = field(default_factory=lambda: _env("ANTHROPIC_MODEL", "claude-haiku-4-5"))

    # Email (optional, for sending weekly summary / POs)
    smtp_host: str = field(default_factory=lambda: _env("SMTP_HOST"))
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 587))
    smtp_user: str = field(default_factory=lambda: _env("SMTP_USER"))
    smtp_password: str = field(default_factory=lambda: _env("SMTP_PASSWORD"))
    smtp_from: str = field(default_factory=lambda: _env("SMTP_FROM"))
    owner_email: str = field(default_factory=lambda: _env("SSP_OWNER_EMAIL"))

    def sqlite_path(self) -> Path | None:
        if self.database_url.startswith("sqlite:///"):
            return Path(self.database_url.removeprefix("sqlite:///"))
        return None


def get_settings() -> Settings:
    return Settings()
