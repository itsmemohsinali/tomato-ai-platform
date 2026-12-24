"""JSON output guardrail: an answer to a request with `response_format` of type `json_schema` or
`json_object` is checked before it is sent, and an invalid one gets one corrective call."""

import re
from dataclasses import dataclass
from enum import StrEnum
from itertools import islice
from typing import Final

import orjson
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from tomato_common.json_schema import (
    canonical_json,
    compiled_validator,
    describe_error,
    has_external_ref,
)
from tomato_gateway.errors import InvalidRequestError
from tomato_gateway.schemas import ChatCompletionRequest, ChatMessage

RESPONSE_FORMAT_FIELD = "response_format"
# Enough for the model to fix its answer and for a caller to read; a huge invalid document
# could otherwise produce thousands of errors.
MAX_REPAIR_ERRORS: Final = 10
MAX_REPORTED_ERRORS: Final = 5
# One code fence around the whole answer, as models often add: ```json ... ```
_CODE_FENCE: Final = re.compile(
    r"\A\s*```[A-Za-z]*[ \t]*\n(?P<body>.*?)\n?[ \t]*```\s*\Z", re.DOTALL
)
_REPAIR_PROMPT: Final = (
    "Your previous reply did not match the required JSON format. Errors:\n{errors}\n"
    "Reply with only the corrected JSON, with no other text."
)


class OutputKind(StrEnum):
    JSON_SCHEMA = "json_schema"
    JSON_OBJECT = "json_object"


@dataclass(frozen=True, slots=True)
class OutputRequirement:
    kind: OutputKind
    # None for `json_object`, which only needs a JSON object of any shape.
    validator: Draft202012Validator | None = None


@dataclass(frozen=True, slots=True)
class OutputCheck:
    is_valid: bool
    # The answer without a surrounding code fence; what the caller receives when valid.
    content: str
    errors: tuple[str, ...] = ()


def output_requirement(request: ChatCompletionRequest) -> OutputRequirement | None:
    """What the answer must look like, or None when the request asks for no JSON.

    A broken schema is the caller's mistake: it is refused here, before any provider call.
    """
    response_format = (request.model_extra or {}).get(RESPONSE_FORMAT_FIELD)
    if not isinstance(response_format, dict):
        return None
    match response_format.get("type"):
        case OutputKind.JSON_OBJECT:
            return OutputRequirement(OutputKind.JSON_OBJECT)
        case OutputKind.JSON_SCHEMA:
            spec = response_format.get("json_schema")
            schema = spec.get("schema") if isinstance(spec, dict) else None
            if not isinstance(schema, dict):
                raise InvalidRequestError(
                    "response_format.json_schema.schema must be a JSON object.",
                    param=RESPONSE_FORMAT_FIELD,
                )
            if has_external_ref(schema):
                raise InvalidRequestError(
                    "response_format.json_schema.schema may only use local $ref values "
                    "(starting with '#').",
                    param=RESPONSE_FORMAT_FIELD,
                )
            try:
                return OutputRequirement(
                    OutputKind.JSON_SCHEMA, compiled_validator(canonical_json(schema))
                )
            except SchemaError as exc:
                raise InvalidRequestError(
                    f"response_format.json_schema.schema is not a valid JSON Schema: {exc.message}",
                    param=RESPONSE_FORMAT_FIELD,
                ) from exc
        case _:
            return None


def check_output(requirement: OutputRequirement, text: str) -> OutputCheck:
    content = text
    if fenced := _CODE_FENCE.match(text):
        content = fenced.group("body")
    try:
        value = orjson.loads(content)
    except orjson.JSONDecodeError as exc:
        return OutputCheck(False, content, (f"The reply is not valid JSON: {exc}",))
    if requirement.validator is None:
        if isinstance(value, dict):
            return OutputCheck(True, content)
        return OutputCheck(False, content, ("$: the top level must be a JSON object.",))
    errors = tuple(
        describe_error(error)
        for error in islice(requirement.validator.iter_errors(value), MAX_REPAIR_ERRORS)
    )
    return OutputCheck(not errors, content, errors)


def repair_request(
    request: ChatCompletionRequest, invalid_answer: str, errors: tuple[str, ...]
) -> ChatCompletionRequest:
    """The original conversation, the invalid answer, and what is wrong with it, at temperature
    0. `response_format` is kept, so a provider with native structured output still uses it."""
    instruction = _REPAIR_PROMPT.format(errors="\n".join(f"- {error}" for error in errors))
    messages = [
        *request.messages,
        ChatMessage(role="assistant", content=invalid_answer),
        ChatMessage(role="user", content=instruction),
    ]
    return request.model_copy(update={"messages": messages, "temperature": 0})
