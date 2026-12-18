from pydantic import BaseModel, Field, ValidationError

from ..core.errors import ProviderError
from .base import ProviderAdapter


class _Block(BaseModel):
    type: str
    text: str = ""


class _Usage(BaseModel):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


class _Reply(BaseModel):
    content: list[_Block]
    usage: _Usage
    model: str | None = None
    stop_reason: str | None = None


class AnthropicAdapter(ProviderAdapter):
    protocol = "anthropic"
    name = "anthropic"

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.anthropic.com/v1"):
        self.api_key, self.model, self.base_url = api_key, model, base_url

    def request_parts(self, messages, max_tokens):
        # Anthropic takes the system prompt as a separate field.
        system = "\n".join(m["content"] for m in messages if m["role"] == "system")
        convo = [m for m in messages if m["role"] != "system"]
        body = {"model": self.model, "max_tokens": max_tokens, "messages": convo}
        if system:
            body["system"] = system
        return (
            f"{self.base_url}/messages",
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            body,
        )

    async def complete(self, messages, max_tokens, timeout):
        url, headers, body = self.request_parts(messages, max_tokens)
        d = await self._post(url, headers, body, timeout)
        try:
            reply = _Reply.model_validate(d)
        except ValidationError:
            raise ProviderError("Invalid Anthropic completion", 502) from None
        return {
            "finish_reason": "length" if reply.stop_reason == "max_tokens" else "stop",
            "text": "".join(b.text for b in reply.content if b.type == "text"),
            "prompt_tokens": reply.usage.input_tokens,
            "completion_tokens": reply.usage.output_tokens,
            "model": reply.model or self.model,
        }
