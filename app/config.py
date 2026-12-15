from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5432/gateway"
    redis_url: str = "redis://localhost:6379/0"
    admin_token: str = "change-me"

    openai_api_key: str | None = None
    openai_model: str = ""
    anthropic_api_key: str | None = None
    anthropic_model: str = ""
    ollama_base_url: str | None = None
    ollama_model: str = ""

    provider_order: str = "openai,anthropic,ollama"

    request_timeout: float = 30.0
    max_attempts: int = 2
    breaker_threshold: int = 5
    breaker_cooldown: int = 30

    # USD per 1M tokens
    openai_input_price: float = 0.0
    openai_output_price: float = 0.0
    anthropic_input_price: float = 0.0
    anthropic_output_price: float = 0.0
    ollama_input_price: float = 0.0
    ollama_output_price: float = 0.0

    def price(self, provider: str) -> tuple[float, float]:
        return (
            getattr(self, f"{provider}_input_price", 0.0),
            getattr(self, f"{provider}_output_price", 0.0),
        )
