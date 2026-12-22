"""Gateway errors, rendered in the OpenAI error envelope with a stable machine-readable code."""

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, ClassVar, Self, cast

import orjson
import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from redis.exceptions import RedisError
from starlette.responses import Response

logger = structlog.get_logger(__name__)

TRACE_ID_HEADER = "X-Tomato-Trace-Id"


class GatewayError(Exception):
    status_code: ClassVar[int] = 500
    error_type: ClassVar[str] = "api_error"
    code: ClassVar[str] = "internal_error"
    retry_after_s: int | None = None

    def __init__(
        self,
        message: str,
        *,
        param: str | None = None,
        retry_after_s: int | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.param = param
        if retry_after_s is not None:
            self.retry_after_s = retry_after_s
        self.headers: Mapping[str, str] = headers or {}

    def to_body(self) -> dict[str, Any]:
        return error_body(self.message, self.error_type, self.code, self.param)


class InvalidRequestError(GatewayError):
    status_code = 400
    error_type = "invalid_request_error"
    code = "invalid_request"


class UnsupportedParameterError(InvalidRequestError):
    code = "unsupported_parameter"


class PiiDetectedError(InvalidRequestError):
    code = "pii_detected"

    @classmethod
    def for_types(cls, pii_types: Iterable[str]) -> Self:
        # Types only: the message must never repeat the values it refuses.
        found = ", ".join(sorted(pii_types))
        return cls(
            f"This request contains personal data ({found}). Remove it, or use a route that "
            "redacts personal data instead of refusing it."
        )


class BlockedTopicError(InvalidRequestError):
    code = "blocked_topic"

    @classmethod
    def for_topic(cls, topic: str) -> Self:
        return cls(f"This request is about a topic your team has blocked: {topic}.")


class SchemaValidationFailedError(GatewayError):
    status_code = 422
    error_type = "invalid_response_error"
    code = "schema_validation_failed"

    @classmethod
    def for_errors(cls, errors: Sequence[str], *, repair: str) -> Self:
        listed = "; ".join(errors)
        return cls(
            f"The answer did not match the requested JSON format ({repair}). Errors: {listed}"
        )


class RequestTooLargeError(GatewayError):
    status_code = 413
    error_type = "invalid_request_error"
    code = "request_too_large"


class InvalidApiKeyError(GatewayError):
    status_code = 401
    error_type = "authentication_error"
    code = "invalid_api_key"


class ApiKeyRevokedError(GatewayError):
    status_code = 401
    error_type = "authentication_error"
    code = "api_key_revoked"


class RateLimitExceededError(GatewayError):
    status_code = 429
    error_type = "rate_limit_error"
    code = "rate_limit_exceeded"

    @classmethod
    def for_key(cls, rpm: int, retry_after_ms: int, headers: Mapping[str, str]) -> Self:
        retry_after_s = max(1, -(-retry_after_ms // 1000))
        return cls(
            f"Rate limit of {rpm} requests/min exceeded for this API key. "
            f"Retry after {retry_after_s}s.",
            retry_after_s=retry_after_s,
            headers=headers,
        )


class BudgetExceededError(GatewayError):
    status_code = 429
    error_type = "insufficient_quota"
    code = "budget_exceeded"


class ProviderFailedError(GatewayError):
    status_code = 502
    error_type = "api_error"
    code = "provider_error"


class AllProvidersUnavailableError(GatewayError):
    status_code = 503
    error_type = "api_error"
    code = "all_providers_unavailable"
    retry_after_s = 1


class DeadlineExceededError(GatewayError):
    status_code = 504
    error_type = "api_error"
    code = "deadline_exceeded"


class ServiceNotReadyError(GatewayError):
    status_code = 503
    error_type = "api_error"
    code = "service_not_ready"


class StateStoreUnavailableError(GatewayError):
    status_code = 503
    error_type = "api_error"
    code = "state_store_unavailable"
    retry_after_s = 1


class ClientDisconnectedError(GatewayError):
    """Nobody receives this response; it exists so the handler stops cleanly and logs once."""

    status_code = 499
    error_type = "api_error"
    code = "client_closed_request"


def error_body(
    message: str, error_type: str, code: str, param: str | None = None
) -> dict[str, Any]:
    return {"error": {"message": message, "type": error_type, "param": param, "code": code}}


def _json_response(request: Request, status_code: int, body: dict[str, Any]) -> Response:
    response = Response(orjson.dumps(body), status_code=status_code, media_type="application/json")
    # A traced request's refusal names its trace too, so the caller can quote it.
    if trace_id := getattr(request.state, "trace_id", None):
        response.headers[TRACE_ID_HEADER] = trace_id
    return response


async def _handle_gateway_error(request: Request, exc: Exception) -> Response:
    gateway_error = cast(GatewayError, exc)
    response = _json_response(request, gateway_error.status_code, gateway_error.to_body())
    response.headers.update(gateway_error.headers)
    if gateway_error.retry_after_s is not None:
        response.headers["Retry-After"] = str(gateway_error.retry_after_s)
    return response


async def _handle_validation_error(request: Request, exc: Exception) -> Response:
    message = _describe_validation_error(cast(RequestValidationError, exc))
    return _json_response(request, 400, InvalidRequestError(message).to_body())


async def _handle_redis_error(request: Request, exc: Exception) -> Response:
    logger.warning("state_store_unavailable", error=str(exc))
    return await _handle_gateway_error(
        request, StateStoreUnavailableError("Temporarily unavailable. Retry shortly.")
    )


async def _handle_unexpected_error(request: Request, exc: Exception) -> Response:
    logger.exception("unhandled_error", error=type(exc).__name__)
    return _json_response(request, 500, GatewayError("Internal server error.").to_body())


def _describe_validation_error(exc: RequestValidationError) -> str:
    first = exc.errors()[0]
    location = ".".join(str(part) for part in first.get("loc", ()) if part != "body")
    return f"{location}: {first.get('msg', 'invalid value')}" if location else first.get("msg", "")


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(GatewayError, _handle_gateway_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(RedisError, _handle_redis_error)
    app.add_exception_handler(Exception, _handle_unexpected_error)
