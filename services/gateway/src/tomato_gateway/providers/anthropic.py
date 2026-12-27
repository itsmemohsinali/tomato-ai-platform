"""Adapter for the Anthropic Messages API, translating to and from the OpenAI format.

Sampling parameters (temperature, top_p) are never forwarded: Messages API version
2026-10-21 rejects them on every model.
"""

import time
from collections.abc import AsyncIterator, Iterable
from typing import Any, Final

import orjson

from tomato_common.projection import DeploymentConfig
from tomato_gateway.errors import InvalidRequestError
from tomato_gateway.providers.base import Completion, ErrorClass, ProviderAdapter, ProviderError
from tomato_gateway.schemas import (
    OUTPUT_SHAPING_FIELDS,
    PROVIDER_USAGE_FIELD,
    ChatCompletionRequest,
    ChatMessage,
    TokenUsage,
    ToolDefinition,
)

ANTHROPIC_VERSION: Final = "2026-10-21"

FINISH_REASONS: Final = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "pause_turn": "stop",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}

STREAM_ERROR_CLASSES: Final = {
    "rate_limit_error": ErrorClass.RATE_LIMITED,
    "invalid_request_error": ErrorClass.FATAL_CLIENT,
    "authentication_error": ErrorClass.FATAL_PROVIDER,
    "permission_error": ErrorClass.FATAL_PROVIDER,
}


class AnthropicAdapter(ProviderAdapter):
    # JSON output is asked for in the system prompt instead (see `_json_output_instruction`);
    # the gateway checks and, if needed, repairs the answer, so the result is as reliable.
    unsupported_fields = OUTPUT_SHAPING_FIELDS - {"response_format"}

    def _endpoint(self) -> str:
        return f"{self.provider.base_url.rstrip('/')}/v1/messages"

    def _models_endpoint(self) -> str:
        return f"{self.provider.base_url.rstrip('/')}/v1/models"

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "Content-Type": "application/json",
        }

    def _build_body(
        self, request: ChatCompletionRequest, deployment: DeploymentConfig, *, stream: bool
    ) -> dict[str, Any]:
        return build_messages_request(request, deployment, stream=stream)

    def _parse_completion(self, body: dict[str, Any], deployment: DeploymentConfig) -> Completion:
        return to_openai_completion(body, created=int(time.time()))

    async def _translate_stream(
        self, events: AsyncIterator[str], deployment: DeploymentConfig
    ) -> AsyncIterator[dict[str, Any]]:
        translator = AnthropicStreamTranslator(created=int(time.time()))
        async for data in events:
            try:
                event = orjson.loads(data)
            except orjson.JSONDecodeError as exc:
                raise ProviderError(
                    self.name, ErrorClass.RETRYABLE, "Provider sent an invalid stream event."
                ) from exc
            if event.get("type") == "error":
                error = event.get("error") or {}
                raise ProviderError(
                    self.name,
                    STREAM_ERROR_CLASSES.get(error.get("type", ""), ErrorClass.RETRYABLE),
                    f"Provider stream error: {error.get('message', 'unknown error')}",
                )
            for chunk in translator.feed(event):
                yield chunk


def build_messages_request(
    request: ChatCompletionRequest, deployment: DeploymentConfig, *, stream: bool
) -> dict[str, Any]:
    system_parts, messages = convert_messages(request.messages)
    if instruction := _json_output_instruction(request):
        system_parts.append(instruction)
    output_limit = request.output_token_limit or deployment.max_output_tokens
    body: dict[str, Any] = {
        "model": deployment.model_id,
        "max_tokens": min(output_limit, deployment.max_output_tokens),
        "messages": messages,
    }
    if system_parts:
        body["system"] = "\n\n".join(system_parts)
    if request.stop:
        body["stop_sequences"] = [request.stop] if isinstance(request.stop, str) else request.stop
    if request.tools:
        body["tools"] = [convert_tool(tool) for tool in request.tools]
        tool_choice = convert_tool_choice(
            request.tool_choice,
            parallel_tool_calls=request.parallel_tool_calls,
            supports_forced=deployment.supports_forced_tool_choice,
        )
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
    if stream:
        body["stream"] = True
    body.update(deployment.request_overrides)
    return body


def _json_output_instruction(request: ChatCompletionRequest) -> str | None:
    """The Messages API has no `response_format`, so JSON output is requested in words."""
    response_format = (request.model_extra or {}).get("response_format")
    if not isinstance(response_format, dict):
        return None
    if response_format.get("type") == "json_object":
        return "Reply with only a JSON object, with no other text."
    if response_format.get("type") == "json_schema":
        schema = (response_format.get("json_schema") or {}).get("schema")
        return (
            "Reply with only a JSON value that matches this JSON schema, with no other text:\n"
            + orjson.dumps(schema).decode()
        )
    return None


def convert_messages(messages: Iterable[ChatMessage]) -> tuple[list[str], list[dict[str, Any]]]:
    """Split system text out and merge consecutive same-role turns, as Anthropic requires."""
    system_parts: list[str] = []
    converted: list[dict[str, Any]] = []
    for message in messages:
        if message.role in ("system", "developer"):
            if text := _plain_text(message.content):
                system_parts.append(text)
            continue
        if message.role == "tool":
            role, blocks = "user", [_tool_result_block(message)]
        elif message.role == "assistant":
            role, blocks = "assistant", _assistant_blocks(message)
        else:
            role, blocks = "user", _user_blocks(message.content)
        if not blocks:
            continue
        if converted and converted[-1]["role"] == role:
            converted[-1]["content"].extend(blocks)
        else:
            converted.append({"role": role, "content": blocks})
    return system_parts, converted


def convert_tool(tool: ToolDefinition) -> dict[str, Any]:
    converted: dict[str, Any] = {
        "name": tool.function.name,
        "input_schema": tool.function.parameters or {"type": "object", "properties": {}},
    }
    if tool.function.description:
        converted["description"] = tool.function.description
    return converted


def convert_tool_choice(
    tool_choice: str | dict[str, Any] | None,
    *,
    parallel_tool_calls: bool | None,
    supports_forced: bool,
) -> dict[str, Any] | None:
    """Map OpenAI tool_choice; forced choices degrade to `auto` on models that reject them."""
    if tool_choice is None:
        converted: dict[str, Any] | None = None
    elif tool_choice == "auto":
        converted = {"type": "auto"}
    elif tool_choice == "none":
        return {"type": "none"}
    elif tool_choice == "required":
        converted = {"type": "any"} if supports_forced else {"type": "auto"}
    elif isinstance(tool_choice, dict) and tool_choice.get("type") == "function":
        name = (tool_choice.get("function") or {}).get("name")
        if not isinstance(name, str) or not name:
            raise InvalidRequestError("tool_choice.function.name is required.", param="tool_choice")
        converted = {"type": "tool", "name": name} if supports_forced else {"type": "auto"}
    else:
        raise InvalidRequestError("Unsupported tool_choice value.", param="tool_choice")

    if parallel_tool_calls is False:
        converted = {**(converted or {"type": "auto"}), "disable_parallel_tool_use": True}
    return converted


def _plain_text(content: str | list[dict[str, Any]] | None) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content if part.get("type") == "text")


def _user_blocks(content: str | list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks: list[dict[str, Any]] = []
    for part in content:
        part_type = part.get("type")
        if part_type == "text":
            if part.get("text"):
                blocks.append({"type": "text", "text": part["text"]})
        elif part_type == "image_url":
            blocks.append(_image_block(part.get("image_url")))
        else:
            raise InvalidRequestError(
                f"Content part type '{part_type}' is not supported.", param="messages"
            )
    return blocks


def _image_block(image_url: Any) -> dict[str, Any]:
    url = image_url.get("url") if isinstance(image_url, dict) else image_url
    if not isinstance(url, str) or not url:
        raise InvalidRequestError("image_url.url is required.", param="messages")
    if url.startswith("data:"):
        header, _, data = url.partition(",")
        media_type = header.removeprefix("data:").removesuffix(";base64")
        if not data or not header.endswith(";base64"):
            raise InvalidRequestError("Image data URLs must be base64 encoded.", param="messages")
        return {
            "type": "image",
            "source": {"type": "base64", "media_type": media_type, "data": data},
        }
    return {"type": "image", "source": {"type": "url", "url": url}}


def _assistant_blocks(message: ChatMessage) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if text := _plain_text(message.content):
        blocks.append({"type": "text", "text": text})
    for tool_call in message.tool_calls or []:
        try:
            arguments = orjson.loads(tool_call.function.arguments or "{}")
        except orjson.JSONDecodeError as exc:
            raise InvalidRequestError(
                "Tool call arguments must be valid JSON.", param="messages"
            ) from exc
        if not isinstance(arguments, dict):
            raise InvalidRequestError(
                "Tool call arguments must be a JSON object.", param="messages"
            )
        blocks.append(
            {
                "type": "tool_use",
                "id": tool_call.id,
                "name": tool_call.function.name,
                "input": arguments,
            }
        )
    return blocks


def _tool_result_block(message: ChatMessage) -> dict[str, Any]:
    if not message.tool_call_id:
        raise InvalidRequestError("Tool messages require tool_call_id.", param="messages")
    return {
        "type": "tool_result",
        "tool_use_id": message.tool_call_id,
        "content": _plain_text(message.content),
    }


def usage_from_anthropic(usage: dict[str, Any] | None) -> TokenUsage:
    if not usage:
        return TokenUsage()
    cache_read = usage.get("cache_read_input_tokens") or 0
    cache_write = usage.get("cache_creation_input_tokens") or 0
    return TokenUsage(
        # Anthropic reports cached input separately; OpenAI's prompt_tokens includes it.
        prompt_tokens=(usage.get("input_tokens") or 0) + cache_read + cache_write,
        completion_tokens=usage.get("output_tokens") or 0,
        cached_tokens=cache_read,
        cache_write_tokens=cache_write,
    )


def to_openai_completion(message: dict[str, Any], *, created: int) -> Completion:
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in message.get("content") or []:
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            tool_calls.append(
                {
                    "id": block["id"],
                    "type": "function",
                    "function": {
                        "name": block["name"],
                        "arguments": orjson.dumps(block.get("input") or {}).decode(),
                    },
                }
            )
    reply: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts) or None}
    if tool_calls:
        reply["tool_calls"] = tool_calls
    usage = usage_from_anthropic(message.get("usage"))
    body = {
        "id": message.get("id", ""),
        "object": "chat.completion",
        "created": created,
        "model": message.get("model", ""),
        "choices": [
            {
                "index": 0,
                "message": reply,
                "finish_reason": FINISH_REASONS.get(message.get("stop_reason") or "", "stop"),
                "logprobs": None,
            }
        ],
        "usage": usage.to_openai(),
    }
    return Completion(body=body, usage=usage)


class AnthropicStreamTranslator:
    """Turns Anthropic stream events into OpenAI chunks; the last chunk carries usage."""

    def __init__(self, *, created: int) -> None:
        self._created = created
        self._message_id = ""
        self._model = ""
        self._usage: dict[str, Any] = {}
        # Anthropic numbers all content blocks; OpenAI numbers tool calls only.
        self._tool_index_by_block: dict[int, int] = {}

    def feed(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        event_type = event.get("type")
        if event_type == "message_start":
            message = event.get("message") or {}
            self._message_id = message.get("id", "")
            self._model = message.get("model", "")
            self._usage.update(message.get("usage") or {})
            return [self._chunk({"role": "assistant", "content": ""})]
        if event_type == "content_block_start":
            return self._on_block_start(event)
        if event_type == "content_block_delta":
            return self._on_block_delta(event)
        if event_type == "message_delta":
            self._usage.update(event.get("usage") or {})
            stop_reason = (event.get("delta") or {}).get("stop_reason")
            return [self._chunk({}, finish_reason=FINISH_REASONS.get(stop_reason or "", "stop"))]
        if event_type == "message_stop":
            return [self._usage_chunk()]
        return []

    def _on_block_start(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        block = event.get("content_block") or {}
        if block.get("type") == "tool_use":
            tool_index = len(self._tool_index_by_block)
            self._tool_index_by_block[event["index"]] = tool_index
            tool_call = {
                "index": tool_index,
                "id": block["id"],
                "type": "function",
                "function": {"name": block["name"], "arguments": ""},
            }
            return [self._chunk({"tool_calls": [tool_call]})]
        if block.get("type") == "text" and block.get("text"):
            return [self._chunk({"content": block["text"]})]
        return []

    def _on_block_delta(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        delta = event.get("delta") or {}
        if delta.get("type") == "text_delta":
            return [self._chunk({"content": delta.get("text", "")})]
        if delta.get("type") == "input_json_delta":
            tool_index = self._tool_index_by_block.get(event.get("index", -1))
            if tool_index is None:
                return []
            fragment = {
                "index": tool_index,
                "function": {"arguments": delta.get("partial_json", "")},
            }
            return [self._chunk({"tool_calls": [fragment]})]
        return []

    def _base(self) -> dict[str, Any]:
        return {
            "id": self._message_id,
            "object": "chat.completion.chunk",
            "created": self._created,
            "model": self._model,
        }

    def _chunk(self, delta: dict[str, Any], finish_reason: str | None = None) -> dict[str, Any]:
        return {
            **self._base(),
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }

    def _usage_chunk(self) -> dict[str, Any]:
        usage = usage_from_anthropic(self._usage)
        return {
            **self._base(),
            "choices": [],
            "usage": usage.to_openai(),
            PROVIDER_USAGE_FIELD: usage,
        }
