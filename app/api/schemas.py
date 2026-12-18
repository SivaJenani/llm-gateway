from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Message(BaseModel):
    role: str
    content: str


class StreamOptions(BaseModel):
    include_usage: bool = False


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: str | None = Field(
        default=None,
        description="Accepted for SDK compatibility. The gateway selects the configured model.",
    )
    stream: bool = False
    stream_options: StreamOptions | None = None
    messages: list[Message] = Field(min_length=1)
    max_tokens: int = Field(default=512, ge=1, le=8192)


class AssistantMessage(BaseModel):
    role: Literal["assistant"]
    content: str


class Choice(BaseModel):
    index: int
    message: AssistantMessage
    finish_reason: str


class TokenUsage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class GatewayMetadata(BaseModel):
    provider: str
    fallback_used: bool
    attempts: int
    latency_ms: int
    cost_usd: float


class ChatCompletion(BaseModel):
    id: str
    object: Literal["chat.completion"]
    created: int
    model: str
    choices: list[Choice] = Field(min_length=1)
    usage: TokenUsage
    gateway: GatewayMetadata
