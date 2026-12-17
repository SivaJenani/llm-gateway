from typing import Self
from urllib.parse import urlsplit

from pydantic import (
    Field,
    NonNegativeFloat,
    PositiveFloat,
    PositiveInt,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        str_strip_whitespace=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )

    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5432/gateway"
    redis_url: str = "redis://localhost:6379/0"
    admin_token: str = Field(min_length=1, repr=False)

    openai_api_key: str | None = Field(default=None, repr=False)
    openai_model: str = ""
    anthropic_api_key: str | None = Field(default=None, repr=False)
    anthropic_model: str = ""
    ollama_base_url: str | None = None
    ollama_backup_url: str | None = None
    ollama_model: str = ""

    provider_order: str = "openai,anthropic,ollama"

    request_timeout: PositiveFloat = 30.0
    max_attempts: PositiveInt = 2
    breaker_threshold: PositiveInt = 5
    breaker_cooldown: PositiveInt = 30

    # USD per 1M tokens
    openai_input_price: NonNegativeFloat = 0.0
    openai_output_price: NonNegativeFloat = 0.0
    anthropic_input_price: NonNegativeFloat = 0.0
    anthropic_output_price: NonNegativeFloat = 0.0
    ollama_input_price: NonNegativeFloat = 0.0
    ollama_output_price: NonNegativeFloat = 0.0

    @field_validator("provider_order")
    @classmethod
    def validate_order(cls, value: str) -> str:
        names = [name.strip() for name in value.split(",")]
        if set(names) - {"openai", "anthropic", "ollama", "ollama_backup"} or len(names) != len(
            set(names)
        ):
            raise ValueError("PROVIDER_ORDER requires distinct supported provider names")
        return ",".join(names)

    @field_validator("ollama_base_url", "ollama_backup_url")
    @classmethod
    def validate_ollama_url(cls, value: str | None) -> str | None:
        if value:
            url = urlsplit(value)
            if url.scheme not in {"http", "https"} or not url.hostname or url.query or url.fragment:
                raise ValueError("OLLAMA_BASE_URL requires an HTTP or HTTPS base URL")
            if url.port == 0 or url.username is not None or url.password is not None:
                raise ValueError("Invalid Ollama host or port")
        return value

    @model_validator(mode="after")
    def validate_provider_pairs(self) -> Self:
        for provider, endpoint, model in (
            ("OpenAI", self.openai_api_key, self.openai_model),
            ("Anthropic", self.anthropic_api_key, self.anthropic_model),
            ("Ollama", self.ollama_base_url, self.ollama_model),
        ):
            if bool(endpoint) != bool(model):
                raise ValueError(f"Incomplete {provider} configuration")
        return self

    def price(self, provider: str) -> tuple[float, float]:
        return (
            getattr(self, f"{provider}_input_price", 0.0),
            getattr(self, f"{provider}_output_price", 0.0),
        )
