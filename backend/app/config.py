from functools import lru_cache
from typing import Annotated, Literal

from pydantic import BeforeValidator
from pydantic_settings import BaseSettings, SettingsConfigDict

CliProvider = Literal["gemini"]


def _coerce_legacy_provider(_value: object) -> CliProvider:
    # Legacy external CLI providers were removed; coerce old .env values cleanly to Gemini.
    return "gemini"


def _split_csv_origins(raw: str) -> list[str]:
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Shell-free Google Gemini API provider backed exclusively by the 17 PoE 2 MCP tools.
    cli_provider: Annotated[CliProvider, BeforeValidator(_coerce_legacy_provider)] = "gemini"
    cli_timeout_seconds: int = 120
    gemini_api_key: str = ""
    gemini_fast_model: str = "gemini-3.5-flash-lite"
    gemini_auto_model: str = "gemini-3.5-flash"
    gemini_deep_model: str = "gemini-3.1-pro-preview"
    gemini_timeout_seconds: int = 120
    selected_models: dict[str, str] = {}

    # Optional external services
    redis_url: str = ""

    # Optional Path of Exile 2 Client.txt path for the In-Game Overlay (auto-detected if blank)
    poe2_client_txt: str = ""

    # Optional Path of Building 2 install folder for exact overlay character DPS (auto-detected if blank)
    pob2_install_dir: str = ""

    # Live trade price check (opt-in, off by default). It uses the trade site's undocumented
    # api/trade2 endpoints, which Grinding Gear Games has not approved; use at your own risk.
    trade_price_check_enabled: bool = False

    cache_ttl_seconds: int = 43200  # 12 hours
    max_page_chars: int = 12000

    cors_origins: str = "http://localhost:3000,http://localhost:3001"

    @property
    def cors_origin_list(self) -> list[str]:
        return _split_csv_origins(self.cors_origins)

    def active_cli_models(self) -> dict[str, str]:
        return self.cli_models_for(self.cli_provider)

    def cli_models_for(self, _provider: str = "gemini") -> dict[str, str]:
        return {
            "fast": self.gemini_fast_model,
            "auto": self.gemini_auto_model,
            "deep": self.gemini_deep_model,
        }

    def cli_timeout_for(self, _provider: str = "gemini") -> int:
        return self.gemini_timeout_seconds or self.cli_timeout_seconds


@lru_cache
def get_settings() -> Settings:
    return Settings()
