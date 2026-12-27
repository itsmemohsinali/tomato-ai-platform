"""Provider adapter contract.

Routing, retries and streaming are written once against `ProviderAdapter`; each subclass
handles one wire format and always yields OpenAI-shaped completions and chunks.
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, ClassVar

import httpx
import orjson

from tomato_common.projection import DeploymentConfig, ProviderConfig
from tomato_gateway.schemas import ChatCompletionRequest, TokenUsage
from tomato_gateway.sse import iter_sse_data

MAX_ERROR_BODY_BYTES = 2_048
# How OpenAI-compatible APIs and Anthropic word a prompt that is longer than the model's window.
CONTEXT_LENGTH_MARKERS = ("context_length_exceeded", "maximum context length", "prompt is too long")
# Some providers answer 400 when the gateway's own account is at fault: no credit left
# (Anthropic) or a wrong key (Gemini). The caller did nothing wrong, so another provider is tried.
ACCOUNT_FAULT_MARKERS = ("credit balance is too low", "api key not valid", "api_key_invalid")


class ErrorClass(StrEnum):
    RETRYABLE = "retryable"
    RATE_LIMITED = "rate_limited"
    FATAL_CLIENT = "fatal_client"
    FATAL_PROVIDER = "fatal_provider"
    # The provider no longer offers this model; its other models may still answer.
    MODEL_UNAVAILABLE = "model_unavailable"


def classify_status(status_code: int, detail: str = "") -> ErrorClass:
    if status_code == 429:
        return ErrorClass.RATE_LIMITED
    if status_code in (401, 402, 403):
        return ErrorClass.FATAL_PROVIDER
    if status_code == 404:
        return ErrorClass.MODEL_UNAVAILABLE
    if status_code == 400 and any(marker in detail.lower() for marker in ACCOUNT_FAULT_MARKERS):
        return ErrorClass.FATAL_PROVIDER
    if status_code == 408 or status_code >= 500:
        return ErrorClass.RETRYABLE
    return ErrorClass.FATAL_CLIENT


class ProviderError(Exception):
    def __init__(
        self,
        provider: str,
        error_class: ErrorClass,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_s: float | None = None,
        timed_out: bool = False,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.error_class = error_class
        self.message = message
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        self.timed_out = timed_out

    @property
    def is_context_length_exceeded(self) -> bool:
        lowered = self.message.lower()
        return self.status_code == 400 and any(m in lowered for m in CONTEXT_LENGTH_MARKERS)


@dataclass(frozen=True, slots=True)
class Completion:
    body: dict[str, Any]
    # None when the provider sent no usage; accounting then estimates it.
    usage: TokenUsage | None


def _parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        return None


class ProviderAdapter(ABC):
    # Request fields from OUTPUT_SHAPING_FIELDS this wire format cannot honour.
    unsupported_fields: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, provider: ProviderConfig, api_key: str, client: httpx.AsyncClient) -> None:
        self.provider = provider
        self._api_key = api_key
        self._client = client

    @property
    def name(self) -> str:
        return self.provider.name

    @abstractmethod
    def _endpoint(self) -> str: ...

    @abstractmethod
    def _models_endpoint(self) -> str: ...

    @abstractmethod
    def _headers(self) -> dict[str, str]: ...

    @abstractmethod
    def _build_body(
        self, request: ChatCompletionRequest, deployment: DeploymentConfig, *, stream: bool
    ) -> dict[str, Any]: ...

    @abstractmethod
    def _parse_completion(
        self, body: dict[str, Any], deployment: DeploymentConfig
    ) -> Completion: ...

    @abstractmethod
    def _translate_stream(
        self, events: AsyncIterator[str], deployment: DeploymentConfig
    ) -> AsyncIterator[dict[str, Any]]: ...

    async def check(self, timeout_s: float) -> None:
        """Ask the provider for its model list: free, and it fails unless the key is accepted."""
        try:
            response = await self._client.get(
                self._models_endpoint(), headers=self._headers(), timeout=timeout_s
            )
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from exc
        if response.is_error:
            raise self._status_error(response.status_code, response.content, response.headers)

    async def complete(
        self,
        request: ChatCompletionRequest,
        deployment: DeploymentConfig,
        *,
        read_timeout_s: float | None = None,
    ) -> Completion:
        body = self._build_body(request, deployment, stream=False)
        try:
            response = await self._client.post(
                self._endpoint(),
                headers=self._headers(),
                content=orjson.dumps(body),
                timeout=self._timeout(read_timeout_s),
            )
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from exc
        if response.is_error:
            raise self._status_error(response.status_code, response.content, response.headers)
        try:
            payload = orjson.loads(response.content)
        except orjson.JSONDecodeError as exc:
            raise ProviderError(
                self.name, ErrorClass.RETRYABLE, "Provider returned invalid JSON."
            ) from exc
        return self._parse_completion(payload, deployment)

    async def stream(
        self,
        request: ChatCompletionRequest,
        deployment: DeploymentConfig,
        *,
        read_timeout_s: float | None = None,
    ) -> AsyncGenerator[dict[str, Any]]:
        """Yield OpenAI `chat.completion.chunk` dicts; the chunk carrying `usage` comes last.

        `read_timeout_s` bounds the silence between two reads, i.e. the stream idle timeout.
        """
        body = self._build_body(request, deployment, stream=True)
        try:
            async with self._client.stream(
                "POST",
                self._endpoint(),
                headers=self._headers(),
                content=orjson.dumps(body),
                timeout=self._timeout(read_timeout_s),
            ) as response:
                if response.is_error:
                    error_body = await response.aread()
                    raise self._status_error(response.status_code, error_body, response.headers)
                events = iter_sse_data(response.aiter_lines())
                async for chunk in self._translate_stream(events, deployment):
                    yield chunk
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from exc

    def _timeout(self, read_timeout_s: float | None) -> httpx.Timeout:
        defaults = self._client.timeout
        if read_timeout_s is None:
            return defaults
        return httpx.Timeout(
            read_timeout_s, connect=defaults.connect, pool=defaults.pool, write=defaults.write
        )

    def _status_error(self, status_code: int, body: bytes, headers: httpx.Headers) -> ProviderError:
        detail = body[:MAX_ERROR_BODY_BYTES].decode(errors="replace")
        return ProviderError(
            self.name,
            classify_status(status_code, detail),
            f"Provider '{self.name}' returned HTTP {status_code}: {detail}",
            status_code=status_code,
            retry_after_s=_parse_retry_after(headers.get("retry-after")),
        )

    def _transport_error(self, exc: httpx.HTTPError) -> ProviderError:
        return ProviderError(
            self.name,
            ErrorClass.RETRYABLE,
            f"Provider '{self.name}' could not be reached: {type(exc).__name__}",
            timed_out=isinstance(exc, httpx.ReadTimeout),
        )
