from .base import ProviderAdapter


class OpenAIAdapter(ProviderAdapter):
    name = "openai"

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com/v1"):
        self.api_key, self.model, self.base_url = api_key, model, base_url

    async def complete(self, messages, max_tokens, timeout):
        d = await self._post(
            f"{self.base_url}/chat/completions",
            {"Authorization": f"Bearer {self.api_key}"},
            {"model": self.model, "messages": messages, "max_tokens": max_tokens},
            timeout,
        )
        return {
            "text": d["choices"][0]["message"]["content"] or "",
            "prompt_tokens": d["usage"]["prompt_tokens"],
            "completion_tokens": d["usage"]["completion_tokens"],
            "model": d.get("model", self.model),
        }
