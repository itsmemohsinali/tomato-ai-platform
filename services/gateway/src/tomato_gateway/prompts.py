"""Registered prompts: resolve `X-Tomato-Prompt`, check the variables, render the template.

Everything comes from the team config held in memory, so using a prompt adds no store call
to the hot path. A promoted version is served from the next request after its config update.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from tomato_common.json_schema import canonical_json, compiled_validator, describe_error
from tomato_common.projection import PromptVersionConfig, TeamConfig
from tomato_common.prompts import (
    DEFAULT_PROMPT_LABEL,
    PROMPT_LABEL_PATTERN,
    PROMPT_NAME_PATTERN,
    render,
)
from tomato_common.traces import SESSION_ID_PATTERN
from tomato_gateway.errors import InvalidRequestError
from tomato_gateway.schema_guard import RESPONSE_FORMAT_FIELD
from tomato_gateway.schemas import ChatCompletionRequest, ChatMessage

PROMPT_HEADER = "X-Tomato-Prompt"
SESSION_HEADER = "X-Tomato-Session-Id"
VARIABLES_FIELD = "tomato_variables"
MAX_REPORTED_ERRORS = 5

# `name`, `name@label` or `name@v3`.
_REFERENCE = re.compile(
    rf"(?P<name>{PROMPT_NAME_PATTERN})(?:@(?:v(?P<version>[1-9][0-9]{{0,5}})|(?P<label>{PROMPT_LABEL_PATTERN})))?"
)
_SESSION_ID = re.compile(SESSION_ID_PATTERN)


class PromptNotFoundError(InvalidRequestError):
    code = "prompt_not_found"


class PromptVariablesInvalidError(InvalidRequestError):
    code = "prompt_variables_invalid"


@dataclass(frozen=True, slots=True)
class PromptUse:
    name: str
    version: int
    # The label the caller asked for; empty when they pinned a version.
    label: str


def session_id(headers: Mapping[str, str]) -> str:
    value = headers.get(SESSION_HEADER)
    if value is None:
        return ""
    if not _SESSION_ID.fullmatch(value):
        raise InvalidRequestError(
            f"{SESSION_HEADER} must be 1-64 letters, digits, '-' or '_'.", param=SESSION_HEADER
        )
    return value


def apply_prompt(
    chat_request: ChatCompletionRequest, headers: Mapping[str, str], team: TeamConfig
) -> tuple[ChatCompletionRequest, PromptUse | None]:
    """The request with the referenced prompt's messages in front of the caller's own."""
    extras = chat_request.model_extra or {}
    reference = headers.get(PROMPT_HEADER)
    if reference is None:
        if VARIABLES_FIELD in extras:
            raise InvalidRequestError(
                f"{VARIABLES_FIELD} needs a prompt: send the {PROMPT_HEADER} header.",
                param=VARIABLES_FIELD,
            )
        _require_messages(chat_request)
        return chat_request, None
    use, version = _resolve(reference, team)
    values = extras.get(VARIABLES_FIELD, {})
    _check_variables(values, version.variables_schema)
    rendered = [
        ChatMessage(role=message.role, content=render(message.content, values))
        for message in version.messages
    ]
    update: dict[str, Any] = {"messages": [*rendered, *chat_request.messages]}
    if chat_request.temperature is None and version.temperature is not None:
        update["temperature"] = version.temperature
    if version.response_format is not None and RESPONSE_FORMAT_FIELD not in extras:
        update[RESPONSE_FORMAT_FIELD] = version.response_format
    return chat_request.model_copy(update=update), use


def _resolve(reference: str, team: TeamConfig) -> tuple[PromptUse, PromptVersionConfig]:
    match = _REFERENCE.fullmatch(reference)
    if match is None:
        raise PromptNotFoundError(
            f"{PROMPT_HEADER} must be 'name', 'name@label' or 'name@v<number>'.",
            param=PROMPT_HEADER,
        )
    name = match["name"]
    prompt = team.prompts.get(name)
    if prompt is None:
        raise PromptNotFoundError(f"Your team has no prompt '{name}'.", param=PROMPT_HEADER)
    if match["version"] is not None:
        number, label = int(match["version"]), ""
    else:
        label = match["label"] or DEFAULT_PROMPT_LABEL
        labelled = prompt.labels.get(label)
        if labelled is None:
            raise PromptNotFoundError(
                f"Prompt '{name}' has no label '{label}'.", param=PROMPT_HEADER
            )
        number = labelled
    version = prompt.versions.get(number)
    if version is None:
        raise PromptNotFoundError(f"Prompt '{name}' has no version {number}.", param=PROMPT_HEADER)
    return PromptUse(name=name, version=number, label=label), version


def _check_variables(values: Any, schema: dict[str, Any]) -> None:
    if not isinstance(values, dict):
        raise PromptVariablesInvalidError(
            f"{VARIABLES_FIELD} must be a JSON object.", param=VARIABLES_FIELD
        )
    validator = compiled_validator(canonical_json(schema))
    errors = sorted(validator.iter_errors(values), key=lambda error: list(error.path))
    if errors:
        described = "; ".join(describe_error(error) for error in errors[:MAX_REPORTED_ERRORS])
        raise PromptVariablesInvalidError(
            f"{VARIABLES_FIELD} do not match the prompt: {described}", param=VARIABLES_FIELD
        )


def _require_messages(chat_request: ChatCompletionRequest) -> None:
    # Only a prompt may stand in for the messages; a plain request still needs at least one.
    if not chat_request.messages:
        raise InvalidRequestError(
            "messages: List should have at least 1 item after validation, not 0",
            param="messages",
        )
