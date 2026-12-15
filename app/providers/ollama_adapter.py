from pydantic import BaseModel, Field, ValidationError

from ..core.errors import ProviderError
from .base import ProviderAdapter


class _Message(BaseModel):
    content: str


class _Reply(BaseModel):
    message: _Message
    prompt_eval_count: int = Field(default=0, ge=0)
    eval_count: int = Field(default=0, ge=0)
    done_reason: str | None = None
    model: str | None = None


class OllamaAdapter(ProviderAdapter):
    name = "ollama"

    def __init__(self, base_url: str, model: str):
        self.base_url, self.model = base_url.rstrip("/"), model

    async def complete(self, messages, max_tokens, timeout):
        d = await self._post(
            f"{self.base_url}/api/chat",
            {},
            {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "options": {"num_predict": max_tokens},
            },
            timeout,
        )
        try:
            reply = _Reply.model_validate(d)
        except ValidationError:
            raise ProviderError("Invalid Ollama completion", 502) from None
        return {
            "finish_reason": "length" if reply.done_reason == "length" else "stop",
            "text": reply.message.content,
            "prompt_tokens": reply.prompt_eval_count,
            "completion_tokens": reply.eval_count,
            "model": reply.model or self.model,
        }
