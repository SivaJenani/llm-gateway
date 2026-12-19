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

    audit_token: str | None = Field(default=None, repr=False)
    metrics_token: str | None = Field(default=None, repr=False)
    otel_exporter_otlp_traces_endpoint: str | None = None
    dashboard_origin: str = "http://localhost:8000"
    team_rpm_limit: PositiveInt = 600
    signup_budget_usd: NonNegativeFloat | None = None
    team_tpm_limit: PositiveInt = 500000
    max_body_bytes: PositiveInt = 131072
    model_prices: dict[str, tuple[NonNegativeFloat, NonNegativeFloat]] = Field(default_factory=dict)

    @field_validator("dashboard_origin")
    @classmethod
    def exact_origin(cls, value: str) -> str:
        url = urlsplit(value)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or "*" in value
            or url.username
            or url.password
            or url.path
            or url.query
            or url.fragment
        ):
            raise ValueError("DASHBOARD_ORIGIN must be an exact HTTP origin")
        return value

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
        if self.admin_token in {"change-me", "change-me-to-a-long-random-string"}:
            raise ValueError("Replace the example ADMIN_TOKEN before startup")
        if self.audit_token == self.admin_token:
            raise ValueError("Admin and audit credentials must differ")
        for provider, endpoint, model in (
            ("OpenAI", self.openai_api_key, self.openai_model),
            ("Anthropic", self.anthropic_api_key, self.anthropic_model),
            ("Ollama", self.ollama_base_url, self.ollama_model),
        ):
            if bool(endpoint) != bool(model):
                raise ValueError(f"Incomplete {provider} configuration")
        return self

    def price(self, provider: str, model: str = "") -> tuple[float, float]:
        override = self.model_prices.get(f"{provider}/{model}")
        if override is not None:
            return override
        if provider == "ollama_backup":
            provider = "ollama"
        return (
            getattr(self, f"{provider}_input_price", 0.0),
            getattr(self, f"{provider}_output_price", 0.0),
        )
