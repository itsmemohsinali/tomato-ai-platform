"""Prompt templates: `{{name}}` placeholders, shared by the registry (which checks them when a
version is saved) and the gateway (which fills them in on every request)."""

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

PROMPT_NAME_PATTERN = r"[a-z0-9][a-z0-9-]{0,63}"
PROMPT_LABEL_PATTERN = r"[a-z0-9][a-z0-9-]{0,31}"
DEFAULT_PROMPT_LABEL = "production"
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]{0,63})\s*\}\}")


def placeholders(texts: Iterable[str]) -> set[str]:
    return {match.group(1) for text in texts for match in _PLACEHOLDER.finditer(text)}


def render(template: str, values: Mapping[str, Any]) -> str:
    """Fill every placeholder in one pass over the template.

    Values are inserted as they are and never scanned again, so a value that itself contains
    `{{other}}` stays literal text: callers cannot inject template syntax. Every placeholder
    must have a value; the variables schema guarantees it before rendering.
    """

    def value_of(match: re.Match[str]) -> str:
        value = values[match.group(1)]
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    return _PLACEHOLDER.sub(value_of, template)
