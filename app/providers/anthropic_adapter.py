from .base import ProviderAdapter


class AnthropicAdapter(ProviderAdapter):
    name = "anthropic"

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.anthropic.com/v1"):
        self.api_key, self.model, self.base_url = api_key, model, base_url

    async def complete(self, messages, max_tokens, timeout):
        # Anthropic takes the system prompt as a separate field.
        system = "\n".join(m["content"] for m in messages if m["role"] == "system")
        convo = [m for m in messages if m["role"] != "system"]
        body = {"model": self.model, "max_tokens": max_tokens, "messages": convo}
        if system:
            body["system"] = system
        d = await self._post(
            f"{self.base_url}/messages",
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            body,
            timeout,
        )
        return {
            "text": "".join(b.get("text", "") for b in d["content"] if b["type"] == "text"),
            "prompt_tokens": d["usage"]["input_tokens"],
            "completion_tokens": d["usage"]["output_tokens"],
            "model": d.get("model", self.model),
        }
