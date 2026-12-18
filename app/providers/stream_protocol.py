"""Parse SSE or newline-delimited JSON without waiting for the next network chunk."""

import json

from ..core.errors import ProviderError


async def frames(response, ndjson):
    buffer = b""
    data: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > 2 * 1024 * 1024:
            raise ProviderError("Provider response too large", 502)
        lines = (buffer + chunk).split(b"\n")
        buffer = lines.pop()
        for line in lines:
            line = line.rstrip(b"\r")
            if ndjson:
                if line.strip():
                    yield line
            elif not line and data:
                yield b"\n".join(data)
                data = []
            elif line.startswith(b"data:"):
                data.append(line[5:].lstrip(b" "))
    if ndjson and buffer.strip():
        yield buffer


def decode(frame, protocol):
    if protocol == "openai" and frame == b"[DONE]":
        return {"done": True}
    d = json.loads(frame)
    if "error" in d:
        raise ProviderError("Provider stream error", 502)
    if protocol == "ollama":
        return {
            "text": d["message"]["content"],
            "model": d.get("model"),
            "done": d["done"],
            "finish": d.get("done_reason"),
            "prompt": d.get("prompt_eval_count"),
            "output": d.get("eval_count"),
        }
    if protocol == "openai":
        choices = d["choices"]
        choice = choices[0] if choices else {}
        usage = d.get("usage") or {}
        return {
            "text": choice.get("delta", {}).get("content"),
            "model": d.get("model"),
            "finish": choice.get("finish_reason"),
            "prompt": usage.get("prompt_tokens"),
            "output": usage.get("completion_tokens"),
        }
    kind = d["type"]
    if kind == "message_start":
        msg = d["message"]
        return {"model": msg["model"], "prompt": msg["usage"]["input_tokens"]}
    if kind == "content_block_delta":
        return {"text": d["delta"].get("text")}
    if kind == "message_delta":
        return {
            "finish": "length" if d["delta"].get("stop_reason") == "max_tokens" else "stop",
            "output": d["usage"]["output_tokens"],
        }
    return {"done": kind == "message_stop"}


async def read_events(response, protocol):
    async for frame in frames(response, protocol == "ollama"):
        try:
            event = decode(frame, protocol)
            if "done" in event and type(event["done"]) is not bool:
                raise ValueError
            for name in ("text", "model", "finish"):
                if event.get(name) is not None and not isinstance(event[name], str):
                    raise ValueError
            for name in ("prompt", "output"):
                if event.get(name) is not None and (
                    type(event[name]) is not int or event[name] < 0
                ):
                    raise ValueError
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError("Malformed provider stream", 502) from None
        yield event
        if event.get("done"):
            return
    raise ProviderError("Incomplete provider stream", 502)
