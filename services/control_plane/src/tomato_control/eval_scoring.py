"""Eval scorers and the confidence interval of a pass rate.

Every scorer gives 0 or 1, so a variant's accuracy is a pass rate and its 95% interval is the
Wilson score interval: exact enough for 0/1 outcomes, correct at 0% and 100% (where the
normal approximation collapses to a zero-width interval), and needs no resampling.
"""

import math
import re
from typing import Annotated, Any, Literal

import orjson
from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_PATTERN_CHARS = 500
Z_95 = 1.959963984540054
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


class ExactMatch(BaseModel):
    """The output equals the expected text, ignoring case and runs of whitespace."""

    model_config = ConfigDict(frozen=True)
    type: Literal["exact_match"]


class JsonFieldsMatch(BaseModel):
    """The output is a JSON object whose listed fields equal the expected object's; numbers may
    differ by up to `tolerance`."""

    model_config = ConfigDict(frozen=True)
    type: Literal["json_fields_match"]
    fields: tuple[str, ...] = Field(min_length=1, max_length=50)
    tolerance: float = Field(default=0.0, ge=0)


class RegexMatch(BaseModel):
    """The pattern is found in the output; the item's `expected` is not used."""

    model_config = ConfigDict(frozen=True)
    type: Literal["regex"]
    pattern: str = Field(min_length=1, max_length=MAX_PATTERN_CHARS)

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, pattern: str) -> str:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"not a valid regular expression: {exc}") from exc
        return pattern


class NumericTolerance(BaseModel):
    """The first number in the output is within `tolerance` of the expected number."""

    model_config = ConfigDict(frozen=True)
    type: Literal["numeric_tolerance"]
    tolerance: float = Field(default=0.0, ge=0)


type ScorerConfig = Annotated[
    ExactMatch | JsonFieldsMatch | RegexMatch | NumericTolerance, Field(discriminator="type")
]


class Scorer(BaseModel):
    """Wrapper that parses any scorer config from the `{"type": ...}` JSON stored with a run."""

    model_config = ConfigDict(frozen=True)
    config: ScorerConfig

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> "Scorer":
        return cls.model_validate({"config": raw})

    def score(self, output: str, expected: Any) -> float:
        match self.config:
            case ExactMatch():
                return float(_normalised(output) == _normalised(_as_text(expected)))
            case JsonFieldsMatch(fields=fields, tolerance=tolerance):
                return float(_fields_match(output, expected, fields, tolerance))
            case RegexMatch(pattern=pattern):
                return float(re.search(pattern, output) is not None)
            case NumericTolerance(tolerance=tolerance):
                found = _NUMBER.search(output)
                target = _number(expected)
                return float(
                    found is not None
                    and target is not None
                    and abs(float(found.group()) - target) <= tolerance
                )


def wilson_interval(passes: int, total: int) -> tuple[float, float]:
    """The 95% Wilson score interval of `passes / total`; (0, 1) when there is no data."""
    if total <= 0:
        return 0.0, 1.0
    rate = passes / total
    z2 = Z_95 * Z_95
    centre = (rate + z2 / (2 * total)) / (1 + z2 / total)
    margin = (Z_95 / (1 + z2 / total)) * math.sqrt(
        rate * (1 - rate) / total + z2 / (4 * total * total)
    )
    # At 0% and 100% the edge is exact; rounding must not move it.
    low = 0.0 if passes == 0 else max(0.0, centre - margin)
    high = 1.0 if passes == total else min(1.0, centre + margin)
    return low, high


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else orjson.dumps(value).decode()


def _normalised(text: str) -> str:
    return " ".join(text.split()).casefold()


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and (found := _NUMBER.fullmatch(value.strip())):
        return float(found.group())
    return None


def _fields_match(output: str, expected: Any, fields: tuple[str, ...], tolerance: float) -> bool:
    try:
        answer = orjson.loads(output)
    except orjson.JSONDecodeError:
        return False
    if not isinstance(answer, dict) or not isinstance(expected, dict):
        return False
    for field in fields:
        if field not in answer or field not in expected:
            return False
        got, want = answer[field], expected[field]
        got_number, want_number = _number(got), _number(want)
        if not isinstance(got, str) and got_number is not None and want_number is not None:
            if abs(got_number - want_number) > tolerance:
                return False
        elif got != want:
            return False
    return True
