from pydantic import BaseModel, Field, ValidationError

from ..core.errors import ProviderError
from .base import ProviderAdapter


class _Message(BaseModel):
    content: str | None


class _Choice(BaseModel):
    message: _Message
    finish_reason: str = "stop"


class _Usage(BaseModel):
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)


class _Completion(BaseModel):
    choices: list[_Choice] = Field(min_length=1)
    usage: _Usage
    model: str | None = None


class OpenAIAdapter(ProviderAdapter):
    protocol = "openai"
    name = "openai"

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com/v1"):
        self.api_key, self.model, self.base_url = api_key, model, base_url

    def request_parts(self, messages, max_tokens):
        return (
            f"{self.base_url}/chat/completions",
            {"Authorization": f"Bearer {self.api_key}"},
            {"model": self.model, "messages": messages, "max_tokens": max_tokens},
        )

    async def complete(self, messages: list[dict], max_tokens: int, timeout: float) -> dict:
        url, headers, body = self.request_parts(messages, max_tokens)
        d = await self._post(url, headers, body, timeout)
        try:
            reply = _Completion.model_validate(d)
        except ValidationError:
            raise ProviderError("Invalid OpenAI completion", 502) from None
        choice = reply.choices[0]
        return {
            "finish_reason": choice.finish_reason,
            "text": choice.message.content or "",
            "prompt_tokens": reply.usage.prompt_tokens,
            "completion_tokens": reply.usage.completion_tokens,
            "model": reply.model or self.model,
        }
