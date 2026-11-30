import os
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field

# Resolve the backend directory (3 levels up from this file: core → app → backend)
base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# In production the hosting platform injects real env vars — no file needed.
# In local dev we load from .env.local. Fall back to .env for backwards compat.
_env_local = os.path.join(base_dir, ".env.local")
_env_fallback = os.path.join(base_dir, ".env")
env_path = _env_local if os.path.exists(_env_local) else _env_fallback

class Settings(BaseSettings):
    supabase_url: str
    supabase_secret_key: str
    database_url: str
    frontend_url: str = "http://localhost:5173"
    backend_sentry_dsn: str = ""
    app_env: str = "development"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "gemma4:e4b"
    ollama_timeout_seconds: float = Field(default=120, gt=0, le=300)
    geoapify_api_key: str = Field(default="", repr=False)
    address_lookup_daily_limit: int = Field(default=2500, ge=0, le=3000)
    push_delivery_enabled: bool = False
    push_allowed_app_ids: list[str] = []
    expo_push_access_token: str = ""
    stripe_secret_key: str = ""
    stripe_account_id: str = ""
    stripe_webhook_secret: str = ""
    billing_onboarding_enabled: bool = False
    billing_notifications_enabled: bool = False
    billing_usage_finalization_enabled: bool = False
    billing_settlement_enabled: bool = False
    billing_settlement_live_enabled: bool = False
    billing_usage_tax_mode: str = "unconfigured"
    stripe_usage_tax_code: str = ""
    billing_operator_user_ids: list[str] = []
    stripe_standard_monthly_price_id: str = ""
    stripe_standard_annual_price_id: str = ""
    stripe_founding_monthly_price_id: str = ""
    stripe_standard_additional_client_price_id: str = ""
    stripe_founding_additional_client_price_id: str = ""

    model_config = SettingsConfigDict(env_file=env_path, env_file_encoding="utf-8", extra="ignore")

settings = Settings()
