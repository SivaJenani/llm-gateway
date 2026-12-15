from .base import ProviderAdapter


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
        return {
            "text": d["message"]["content"],
            "prompt_tokens": d.get("prompt_eval_count", 0),
            "completion_tokens": d.get("eval_count", 0),
            "model": d.get("model", self.model),
        }
