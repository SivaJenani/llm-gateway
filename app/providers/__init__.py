from ..config import Settings
from .anthropic_adapter import AnthropicAdapter
from .base import ProviderAdapter
from .ollama_adapter import OllamaAdapter
from .openai_adapter import OpenAIAdapter


def build_route(settings: Settings) -> list[ProviderAdapter]:
    """Build the ordered provider list from env config. Only providers with
    credentials/models configured are included."""
    available: dict[str, ProviderAdapter] = {}
    if settings.openai_api_key and settings.openai_model:
        available["openai"] = OpenAIAdapter(settings.openai_api_key, settings.openai_model)
    if settings.anthropic_api_key and settings.anthropic_model:
        available["anthropic"] = AnthropicAdapter(
            settings.anthropic_api_key, settings.anthropic_model
        )
    if settings.ollama_base_url and settings.ollama_model:
        available["ollama"] = OllamaAdapter(settings.ollama_base_url, settings.ollama_model)
        if settings.ollama_backup_url:
            backup = OllamaAdapter(settings.ollama_backup_url, settings.ollama_model)
            backup.name = "ollama_backup"
            available[backup.name] = backup

    order = [p.strip() for p in settings.provider_order.split(",") if p.strip()]
    return [available[p] for p in order if p in available]
