import logging
import sys
from collections.abc import MutableMapping
from typing import Any

import orjson
import structlog

from tomato_common.pii import PiiRedactor


def redact_pii(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Replace personal data in every string value of a log event, nested ones included.

    Defence in depth: request content is redacted before anything logs it, but a provider's
    error message or an exception can still quote a prompt.
    """
    redactor = PiiRedactor()
    return {key: _redact_value(value, redactor) for key, value in event_dict.items()}


def _redact_value(value: Any, redactor: PiiRedactor) -> Any:
    if isinstance(value, str):
        return redactor.redact(value)
    if isinstance(value, dict):
        return {key: _redact_value(item, redactor) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_redact_value(item, redactor) for item in value]
    return value


def configure_logging(level: str, *, json_output: bool) -> None:
    """Structured logging for every service; request-scoped fields come from contextvars."""
    renderer: structlog.typing.Processor = (
        structlog.processors.JSONRenderer(serializer=orjson.dumps)
        if json_output
        else structlog.dev.ConsoleRenderer()
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            redact_pii,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level]),
        logger_factory=(
            structlog.BytesLoggerFactory(sys.stdout.buffer)
            if json_output
            else structlog.PrintLoggerFactory()
        ),
        cache_logger_on_first_use=True,
    )
