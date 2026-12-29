from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FUEL_", extra="ignore")

    app_name: str = "TankKoll Halmstad"
    data_dir: Path = Path("./data")
    db_path: Path | None = None

    # Default origin: Frösakull
    origin_lat: float = 56.6525
    origin_lon: float = 12.7422
    origin_label: str = "Frösakull"

    # Search area center: Halmstad
    search_center_lat: float = 56.6745
    search_center_lon: float = 12.8578
    search_radius_m: int = 25000

    # Vehicle defaults
    tank_size_l: float = 60.0
    consumption_l_per_100km: float = 7.5

    # Refresh / rate-limit intervals (seconds)
    here_poll_interval_s: int = 3600 * 4        # 4h -> ~180 calls/mo (1 call per poll)
    google_poll_interval_s: int = 3600 * 4      # 4h -> ~720 calls/mo (4 circles per poll)
    bensinstation_poll_interval_s: int = 3600 * 6
    manual_refresh_cooldown_s: int = 120

    # Hard monthly API call caps (default: conservative zero-cost safety limits)
    google_monthly_limit: int = 800
    here_monthly_limit: int = 500
    tomtom_monthly_limit: int = 200

    # Explicit opt-in flag for HERE Fuel Prices v3 (paid service; disabled by default)
    here_enabled: bool = False

    # Optional regional overrides for bensinstation.nu recommended chain list prices
    # (Swedish city slug, e.g. "Halmstad", "Stockholm", "Goteborg", "Malmo"; empty to disable)
    bensinstation_city: str = "Halmstad"

    # Ephemeral cache TTL for providers whose terms forbid permanent storage (e.g. Google)
    google_ephemeral_ttl_s: int = 3600 * 6
    # Google Places Platform Terms restrict long-term caching/storage of Places content.
    # Default false keeps Google fuel prices in memory only; set true only for personal local use
    # after reviewing Google Maps Platform Terms of Service.
    google_store_history: bool = False

    # API keys (injected at runtime via environment variables — never hardcoded)
    google_maps_api_key: str = ""
    here_api_key: str = ""
    tomtom_api_key: str = ""

    # Optional Telegram Bot notifications (injected via environment variables — never hardcoded)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Optional Vision OCR for Fuel Log photo scanning (pump displays, receipts, app screenshots, dashboards)
    # Default disabled unless FUEL_OCR_API_KEY / GEMINI_API_KEY (or FUEL_OCR_BASE_URL for OpenAI-compatible) is set.
    ocr_provider: str = "gemini"  # "gemini" or "openai" (OpenAI-compatible endpoint)
    ocr_model: str = "gemini-3.5-flash-lite"
    ocr_fallback_model: str = "gemini-3.1-flash-lite"
    ocr_api_key: str = ""
    ocr_base_url: str = ""
    ocr_max_images: int = 2
    ocr_max_image_bytes: int = 4 * 1024 * 1024

    # Scheduler & seeding toggles
    enable_scheduler: bool = True
    seed_sample_data: bool = False

    # Optional security hardening (same-origin SPA needs no CORS by default)
    allowed_origins: str = ""
    admin_token: str = ""
    root_path: str = ""

    # Outbound policy toggle (set false only in isolated tests using local mock servers)
    strict_outbound_urls: bool = True

    @property
    def parsed_allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def resolved_db_path(self) -> Path:
        if self.db_path:
            return self.db_path
        return self.data_dir / "fuel_tracker.db"


@lru_cache
def get_settings() -> Settings:
    import os
    s = Settings()
    # Also accept standard environment variable names without the FUEL_ prefix
    if not s.google_maps_api_key:
        s.google_maps_api_key = os.environ.get("GOOGLE_MAPS_API_KEY", "")
    if not s.here_api_key:
        s.here_api_key = os.environ.get("HERE_API", "") or os.environ.get("HERE_API_KEY", "")
    if not s.tomtom_api_key:
        s.tomtom_api_key = os.environ.get("TOMTOM_API_KEY", "")
    if not s.telegram_bot_token:
        s.telegram_bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not s.telegram_chat_id:
        s.telegram_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not s.ocr_api_key:
        if (s.ocr_provider or "gemini").strip().lower() == "openai":
            s.ocr_api_key = os.environ.get("OPENAI_API_KEY", "") or os.environ.get("GEMINI_API_KEY", "")
        else:
            s.ocr_api_key = os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "")
    return s
