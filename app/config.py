from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

FEATURE_NAMES = ("shop", "service_orders", "ai", "miniapp", "loyalty")

TIER_PRESETS: dict[str, dict[str, bool]] = {
    "basic": dict(shop=True, service_orders=False, ai=False, miniapp=False, loyalty=False),
    "pro": dict(shop=True, service_orders=True, ai=True, miniapp=False, loyalty=False),
    "flagship": dict(shop=True, service_orders=True, ai=True, miniapp=True, loyalty=True),
    "custom": dict(shop=False, service_orders=False, ai=False, miniapp=False, loyalty=False),
}

KNOWN_PROVIDERS = {"mock", "qris", "stars", "midtrans", "qris_static"}
_SECRET_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Features:
    shop: bool
    service_orders: bool
    ai: bool
    miniapp: bool
    loyalty: bool

    def enabled(self) -> list[str]:
        return [n for n in FEATURE_NAMES if getattr(self, n)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True)

    app_env: Literal["dev", "prod"] = "dev"
    bot_token: SecretStr = SecretStr("")
    telegram_webhook_secret: SecretStr = SecretStr("")
    public_base_url: str = ""
    database_url: str = "sqlite+aiosqlite:///./data/app.db"
    admin_ids: str = ""
    admin_api_token: SecretStr = SecretStr("")
    # Superadmin = developer: mengelola file paket dan mengirimnya ke klien. Kosong = fitur nonaktif.
    superadmin_ids: str = ""
    superadmin_api_token: SecretStr = SecretStr("")
    # Branding yang bisa diubah klien tanpa menyentuh kode
    store_name: str = "Ethermind"
    store_tagline: str = "Belanja produk digital, bayar, langsung terkirim."
    support_username: str = ""  # tanpa @, tombol "Hubungi admin" di mini app
    payment_hmac_secret: SecretStr = SecretStr("")
    payment_providers: str = "mock"
    payment_tolerance_seconds: int = 300
    qris_static_payload: str = ""
    midtrans_server_key: SecretStr = SecretStr("")
    midtrans_base_url: str = "https://api.sandbox.midtrans.com"
    midtrans_acquirer: Literal["gopay", "airpay shopee"] = "gopay"
    cors_origins: str = ""
    redis_url: str = ""
    admin_dashboard: bool = True
    landing_page: bool = True
    public_bot_username: str = ""  # tanpa @, dipakai tombol di landing page
    host: str = "127.0.0.1"
    port: int = 8000
    forwarded_allow_ips: str = "127.0.0.1"

    tier: Literal["basic", "pro", "flagship", "custom"] = "flagship"
    feature_shop: bool | None = None
    feature_service_orders: bool | None = None
    feature_ai: bool | None = None
    feature_miniapp: bool | None = None
    feature_loyalty: bool | None = None

    order_ttl_minutes: int = 30
    max_order_lines: int = 10
    max_pending_orders: int = 3
    max_open_service_requests: int = 5
    initdata_max_age_seconds: int = 3600
    rate_limit_per_minute: int = 40
    max_body_bytes: int = 1_000_000
    delivery_max_attempts: int = 6
    delivery_lease_seconds: int = 60
    worker_interval_seconds: int = 20

    ai_provider: Literal["extractive", "anthropic", "orchestrated"] = "extractive"
    anthropic_api_key: SecretStr = SecretStr("")
    # Orkestrasi: urutan dicoba; penyedia yang kena limit dilewati sementara
    ai_chain: str = "nim,gemini,groq"
    nim_api_key: SecretStr = SecretStr("")
    nim_model: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.8-flash"
    groq_api_key: SecretStr = SecretStr("")
    groq_models: str = "openai/gpt-oss-120b,qwen/qwen3-32b"
    ai_model: str = "claude-opus-5-5"
    ai_timeout_seconds: float = 20.0
    ai_min_score: float = 0.2
    ai_max_question_chars: int = 500

    timezone: str = "Asia/Jakarta"
    checkin_points: int = 10

    @property
    def features(self) -> Features:
        base = dict(TIER_PRESETS[self.tier])
        for name in FEATURE_NAMES:
            override = getattr(self, f"feature_{name}")
            if override is not None:
                base[name] = override
        return Features(**base)

    @property
    def admin_id_set(self) -> frozenset[int]:
        return frozenset(int(p) for p in self.admin_ids.split(",") if p.strip())

    @property
    def superadmin_id_set(self) -> frozenset[int]:
        return frozenset(int(p) for p in self.superadmin_ids.split(",") if p.strip())

    @property
    def provider_names(self) -> list[str]:
        return [p.strip() for p in self.payment_providers.split(",") if p.strip()]

    @property
    def ai_chain_names(self) -> list[str]:
        return [p.strip().lower() for p in self.ai_chain.split(",") if p.strip()]

    @property
    def groq_model_list(self) -> list[str]:
        return [p.strip() for p in self.groq_models.split(",") if p.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_prod(self) -> bool:
        return self.app_env == "prod"

    @model_validator(mode="after")
    def _validate(self) -> "Settings":
        for p in self.admin_ids.split(","):
            if p.strip() and not p.strip().lstrip("-").isdigit():
                raise ValueError("ADMIN_IDS harus berisi angka dipisah koma")
        for p in self.superadmin_ids.split(","):
            if p.strip() and not p.strip().lstrip("-").isdigit():
                raise ValueError("SUPERADMIN_IDS harus berisi angka dipisah koma")
        sa_token = self.superadmin_api_token.get_secret_value()
        if sa_token and sa_token == self.admin_api_token.get_secret_value():
            raise ValueError("SUPERADMIN_API_TOKEN harus berbeda dari ADMIN_API_TOKEN")
        if self.is_prod and sa_token and len(sa_token) < 24:
            raise ValueError("SUPERADMIN_API_TOKEN minimal 24 karakter di produksi")
        if len(self.store_name.strip()) > 40 or not self.store_name.strip():
            raise ValueError("STORE_NAME 1-40 karakter")
        unknown = set(self.provider_names) - KNOWN_PROVIDERS
        if unknown:
            raise ValueError(f"PAYMENT_PROVIDERS tidak dikenal: {sorted(unknown)}")
        if not self.provider_names:
            raise ValueError("PAYMENT_PROVIDERS tidak boleh kosong")
        ranges = {
            "order_ttl_minutes": (1, 1440),
            "max_order_lines": (1, 50),
            "max_pending_orders": (1, 20),
            "payment_tolerance_seconds": (30, 3600),
            "initdata_max_age_seconds": (60, 86400),
            "rate_limit_per_minute": (1, 1000),
            "delivery_max_attempts": (1, 20),
            "ai_max_question_chars": (50, 4000),
            "checkin_points": (0, 1000),
        }
        for name, (lo, hi) in ranges.items():
            val = getattr(self, name)
            if not lo <= val <= hi:
                raise ValueError(f"{name.upper()} harus antara {lo} dan {hi}")
        if not 0.0 <= self.ai_min_score <= 1.0:
            raise ValueError("AI_MIN_SCORE harus antara 0 dan 1")
        if self.telegram_webhook_secret.get_secret_value() and not _SECRET_TOKEN_RE.match(
            self.telegram_webhook_secret.get_secret_value()
        ):
            raise ValueError("TELEGRAM_WEBHOOK_SECRET hanya boleh A-Z a-z 0-9 _ -")
        if self.redis_url and not self.redis_url.startswith(("redis://", "rediss://", "unix://")):
            raise ValueError("REDIS_URL harus berawalan redis:// atau rediss://")
        if "qris_static" in self.provider_names:
            from app.payments.qris_static import validate_static_payload

            if not self.qris_static_payload.strip():
                raise ValueError("QRIS_STATIC_PAYLOAD wajib jika PAYMENT_PROVIDERS memuat qris_static")
            validate_static_payload(self.qris_static_payload)
        if "midtrans" in self.provider_names:
            if not self.midtrans_server_key.get_secret_value():
                raise ValueError("MIDTRANS_SERVER_KEY wajib jika PAYMENT_PROVIDERS memuat midtrans")
            if not self.midtrans_base_url.startswith("https://"):
                raise ValueError("MIDTRANS_BASE_URL harus https://")
            if self.is_prod and "sandbox" in self.midtrans_base_url:
                raise ValueError("MIDTRANS_BASE_URL masih sandbox di produksi")
        if self.ai_provider == "anthropic" and not self.anthropic_api_key.get_secret_value():
            raise ValueError("ANTHROPIC_API_KEY wajib jika AI_PROVIDER=anthropic")
        if self.ai_provider == "orchestrated":
            order = self.ai_chain_names
            if not order or any(n not in ("nim", "gemini", "groq") for n in order):
                raise ValueError("AI_CHAIN hanya boleh berisi nim, gemini, groq (dipisah koma)")
            keys = {"nim": self.nim_api_key, "gemini": self.gemini_api_key, "groq": self.groq_api_key}
            if not any(keys[n].get_secret_value() for n in order):
                raise ValueError("AI_PROVIDER=orchestrated butuh minimal satu kunci API (NIM_API_KEY, GEMINI_API_KEY, atau GROQ_API_KEY)")
        if self.is_prod:
            if "mock" in self.provider_names:
                raise ValueError("Provider 'mock' tidak boleh aktif di produksi")
            if not self.bot_token.get_secret_value():
                raise ValueError("BOT_TOKEN wajib di produksi")
            if len(self.telegram_webhook_secret.get_secret_value()) < 16:
                raise ValueError("TELEGRAM_WEBHOOK_SECRET minimal 16 karakter di produksi")
            if len(self.admin_api_token.get_secret_value()) < 24:
                raise ValueError("ADMIN_API_TOKEN minimal 24 karakter di produksi")
            if "qris" in self.provider_names and len(self.payment_hmac_secret.get_secret_value()) < 24:
                raise ValueError("PAYMENT_HMAC_SECRET minimal 24 karakter di produksi")
            if not self.public_base_url.startswith("https://"):
                raise ValueError("PUBLIC_BASE_URL harus https:// di produksi")
        return self


def load_settings(**overrides) -> Settings:
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(x) for x in e['loc']) or 'config'}: {e['msg']}" for e in exc.errors()
        )
        raise ConfigError(f"Konfigurasi tidak valid: {problems}") from None
