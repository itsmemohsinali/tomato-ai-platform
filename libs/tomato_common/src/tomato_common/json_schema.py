"""JSON Schema handling shared by the registry (prompt variables) and the gateway (prompt
variables and `response_format` answers)."""

from functools import lru_cache
from typing import Any

import orjson
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from referencing import Registry

_VALIDATOR_CACHE_SIZE = 256


def canonical_json(schema: Any) -> str:
    """One spelling per schema, so key order does not make a second cache entry."""
    return orjson.dumps(schema, option=orjson.OPT_SORT_KEYS).decode()


@lru_cache(maxsize=_VALIDATOR_CACHE_SIZE)
def compiled_validator(canonical_schema: str) -> Draft202012Validator:
    """Compiling a schema is the expensive part, so each distinct schema is compiled once.

    Raises `jsonschema.exceptions.SchemaError` for an invalid schema. The empty registry means
    a `$ref` to a URL is never fetched: a client-supplied schema must not make a service call
    out to arbitrary addresses (callers refuse such schemas with `has_external_ref` first).
    """
    schema = orjson.loads(canonical_schema)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, registry=Registry())


def has_external_ref(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            (key in ("$ref", "$dynamicRef") and isinstance(item, str) and not item.startswith("#"))
            or has_external_ref(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(has_external_ref(item) for item in value)
    return False


def describe_error(error: ValidationError) -> str:
    """`$.path[0]: message`, short enough to show a caller or a model."""
    path = "$" + "".join(
        f"[{part}]" if isinstance(part, int) else f".{part}" for part in error.absolute_path
    )
    return f"{path}: {error.message}"
