"""OpenAI chat-completions request model and the normalised token usage.

Known fields are validated; unknown fields are kept (extra="allow") and passed through to
OpenAI-format providers. Fields prefixed with `tomato_` are gateway extensions and are never
forwarded.
"""

from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TOMATO_FIELD_PREFIX = "tomato_"
# Chunk field carrying a provider's full TokenUsage from an adapter to accounting; it holds
# details the OpenAI usage shape has no place for and is never sent to the client.
PROVIDER_USAGE_FIELD = "_tomato_usage"

# Fields that change what the answer contains, not just how it is sampled. A provider that
# cannot honour one must not be chosen: dropping it silently would return the wrong shape.
OUTPUT_SHAPING_FIELDS: Final = frozenset(
    {
        "logprobs",
        "top_logprobs",
        "logit_bias",
        "response_format",
        "audio",
        "modalities",
        "prediction",
    }
)
_NO_EFFECT_VALUES: Final[tuple[Any, ...]] = ({"type": "text"}, ["text"])


class FunctionCall(BaseModel):
    name: str
    arguments: str


class ToolCall(BaseModel):
    # Keeps `extra_content`, where Gemini puts a signature it wants back on the next turn.
    model_config = ConfigDict(extra="allow")

    id: str
    type: Literal["function"] = "function"
    function: FunctionCall


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None
    name: str | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None


class FunctionDefinition(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = Field(min_length=1, max_length=128)
    description: str | None = None
    parameters: dict[str, Any] | None = None


class ToolDefinition(BaseModel):
    type: Literal["function"] = "function"
    function: FunctionDefinition


class StreamOptions(BaseModel):
    model_config = ConfigDict(extra="allow")

    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1, max_length=256)
    # May be empty when a registered prompt supplies the messages; checked after rendering.
    messages: list[ChatMessage] = Field(max_length=500)
    stream: bool = False
    stream_options: StreamOptions | None = None
    tools: list[ToolDefinition] | None = Field(default=None, max_length=128)
    tool_choice: str | dict[str, Any] | None = None
    parallel_tool_calls: bool | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    max_tokens: int | None = Field(default=None, ge=1)
    max_completion_tokens: int | None = Field(default=None, ge=1)
    stop: str | list[str] | None = None
    n: int | None = None

    @field_validator("n")
    @classmethod
    def _single_choice_only(cls, value: int | None) -> int | None:
        if value is not None and value != 1:
            raise ValueError("only n=1 is supported")
        return value

    @property
    def output_token_limit(self) -> int | None:
        return self.max_completion_tokens or self.max_tokens

    @property
    def include_usage_in_stream(self) -> bool:
        return self.stream_options is not None and self.stream_options.include_usage

    @property
    def has_images(self) -> bool:
        return any(
            isinstance(message.content, list)
            and any(part.get("type") == "image_url" for part in message.content)
            for message in self.messages
        )

    @property
    def output_shaping_fields(self) -> frozenset[str]:
        extra = self.model_extra or {}
        return frozenset(
            name
            for name in OUTPUT_SHAPING_FIELDS
            if (value := extra.get(name)) and value not in _NO_EFFECT_VALUES
        )

    def provider_payload(self) -> dict[str, Any]:
        """Request body without gateway-only fields, ready for OpenAI-format providers."""
        payload = self.model_dump(exclude_none=True, exclude={"model", "stream", "stream_options"})
        return {
            key: value for key, value in payload.items() if not key.startswith(TOMATO_FIELD_PREFIX)
        }


class TokenUsage(BaseModel):
    """Token counts as the provider reported them. `prompt_tokens` is the OpenAI-style total
    and includes cache reads (`cached_tokens`) and cache writes (`cache_write_tokens`)."""

    model_config = ConfigDict(frozen=True)

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @classmethod
    def from_openai(cls, usage: dict[str, Any] | None) -> "TokenUsage":
        if not usage:
            return cls()
        details = usage.get("prompt_tokens_details") or {}
        return cls(
            prompt_tokens=usage.get("prompt_tokens") or 0,
            completion_tokens=usage.get("completion_tokens") or 0,
            cached_tokens=details.get("cached_tokens") or 0,
        )

    def to_openai(self) -> dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "prompt_tokens_details": {"cached_tokens": self.cached_tokens},
        }
