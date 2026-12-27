"""Adapter for providers that speak the OpenAI chat-completions wire format (OpenAI, Gemini)."""

from collections.abc import AsyncIterator
from typing import Any

import orjson

from tomato_common.projection import DeploymentConfig
from tomato_gateway.providers.base import Completion, ErrorClass, ProviderAdapter, ProviderError
from tomato_gateway.schemas import ChatCompletionRequest, TokenUsage
from tomato_gateway.sse import DONE_MARKER

GEMINI_MODEL_PREFIX = "gemini-"
# Gemini refuses a conversation whose tool calls lack the signature it issued with them. Calls
# made by another provider's model have none, and many clients drop it; Google documents this
# value for those cases.
_NO_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}


class OpenAICompatibleAdapter(ProviderAdapter):
    def _endpoint(self) -> str:
        return f"{self.provider.base_url.rstrip('/')}/chat/completions"

    def _models_endpoint(self) -> str:
        return f"{self.provider.base_url.rstrip('/')}/models"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}

    def _build_body(
        self, request: ChatCompletionRequest, deployment: DeploymentConfig, *, stream: bool
    ) -> dict[str, Any]:
        body = request.provider_payload()
        body["model"] = deployment.model_id
        _prepare_tool_calls(
            body["messages"], is_gemini=deployment.model_id.startswith(GEMINI_MODEL_PREFIX)
        )
        if stream:
            body["stream"] = True
            # Usage is always requested so accounting works even when the client did not ask.
            body["stream_options"] = {"include_usage": True}
        body.update(deployment.request_overrides)
        return body

    def _parse_completion(self, body: dict[str, Any], deployment: DeploymentConfig) -> Completion:
        usage = body.get("usage")
        return Completion(body=body, usage=TokenUsage.from_openai(usage) if usage else None)

    async def _translate_stream(
        self, events: AsyncIterator[str], deployment: DeploymentConfig
    ) -> AsyncIterator[dict[str, Any]]:
        async for data in events:
            if data == DONE_MARKER:
                return
            try:
                chunk = orjson.loads(data)
            except orjson.JSONDecodeError as exc:
                raise ProviderError(
                    self.name, ErrorClass.RETRYABLE, "Provider sent an invalid stream event."
                ) from exc
            if "error" in chunk:
                raise ProviderError(
                    self.name, ErrorClass.RETRYABLE, f"Provider stream error: {chunk['error']}"
                )
            yield chunk


def _prepare_tool_calls(messages: list[dict[str, Any]], *, is_gemini: bool) -> None:
    """Gemini needs a signature on the first call of each step; other providers must not see
    the field."""
    for message in messages:
        calls = message.get("tool_calls") or []
        if is_gemini and calls:
            calls[0].setdefault("extra_content", _NO_SIGNATURE)
        elif not is_gemini:
            for call in calls:
                call.pop("extra_content", None)
