"""Which requests may use the response cache, the keys an answer is kept under, and which
answers are good enough to keep. Pure logic: the cache store itself is in `cache.py`."""

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final, Self

import orjson
from pydantic import BaseModel, ConfigDict, Field

from tomato_common.projection import CachePolicy, DeploymentConfig, RoutePolicy
from tomato_gateway.accounting import MeteredUsage
from tomato_gateway.question_words import telling_words
from tomato_gateway.schemas import ChatCompletionRequest, ChatMessage, TokenUsage

CACHE_HEADER = "X-Tomato-Cache"
CACHE_CONTROL_HEADER = "X-Tomato-Cache-Control"
NO_CACHE = "no-cache"
# Above this the caller asked for variety, which a stored answer would defeat.
MAX_CACHED_TEMPERATURE: Final = 0.3
# A replayed stream sends the answer in groups of whole words of about this many characters.
REPLAY_CHUNK_CHARS: Final = 20
_ROUTING_FIELDS: Final = frozenset({"strategy", "candidates", "strict_model"})
# Splits after whitespace and before the next word, so every piece is one word plus its spaces.
_WORD_BOUNDARY: Final = re.compile(r"(?<=\s)(?=\S)")


class BypassReason(StrEnum):
    DISABLED = "disabled"
    NO_CACHE_HEADER = "no_cache_header"
    CHAOS = "chaos"
    TOOLS = "tools"
    NON_TEXT = "non_text"
    OUTPUT_SHAPING = "output_shaping"
    HIGH_TEMPERATURE = "high_temperature"


def wants_no_cache(header_value: str | None) -> bool:
    if not header_value:
        return False
    return NO_CACHE in {part.strip().lower() for part in header_value.split(",")}


def bypass_reason(
    request: ChatCompletionRequest, policy: CachePolicy, *, no_cache: bool, chaos: bool
) -> BypassReason | None:
    """Why this request must neither read nor write the cache, or None when it may.

    Tool steps depend on live data. Only text is keyed reliably, so a question about an image
    is never matched. Output-shaping fields (JSON schema, logprobs) need checks or data a
    stored answer cannot give. Chaos requests must exercise routing, not get a stored answer.
    """
    if not policy.enabled:
        return BypassReason.DISABLED
    if no_cache:
        return BypassReason.NO_CACHE_HEADER
    if chaos:
        return BypassReason.CHAOS
    if (
        request.tools
        or request.tool_choice is not None
        or any(message.role == "tool" or message.tool_calls for message in request.messages)
    ):
        return BypassReason.TOOLS
    if any(
        isinstance(message.content, list)
        and any(part.get("type") != "text" for part in message.content)
        for message in request.messages
    ):
        return BypassReason.NON_TEXT
    if request.output_shaping_fields:
        return BypassReason.OUTPUT_SHAPING
    # An unset temperature is eligible: the caller did not ask for variety.
    if (
        request.temperature is not None
        and request.temperature > MAX_CACHED_TEMPERATURE
        and not policy.allow_high_temperature
    ):
        return BypassReason.HIGH_TEMPERATURE
    return None


@dataclass(frozen=True, slots=True)
class Question:
    """The last user message, as the meaning layer looks it up."""

    key: str
    text: str


@dataclass(frozen=True, slots=True)
class CacheKeys:
    exact: str
    # None when this request may only be matched word for word.
    question: Question | None = None


def cache_keys(
    team_id: str, route: str, policy: RoutePolicy, request: ChatCompletionRequest
) -> CacheKeys:
    return CacheKeys(
        exact=exact_key(team_id, route, policy, request),
        question=(_question(team_id, route, policy, request) if policy.cache.semantic else None),
    )


def exact_key(team_id: str, route: str, policy: RoutePolicy, request: ChatCompletionRequest) -> str:
    """Key of the answer to exactly this request of this team.

    Covers the whole conversation and every field sent to the provider, so another system
    prompt, earlier turn, number or sampling setting is another key. The route's routing
    fields are included: changing a route's models stops serving the old models' answers.
    `stream` is left out, so a streamed and a non-streamed call share one entry.
    """
    return f"cache:x:{{{team_id}}}:{_digest(_canonical(route, policy, request))}"


def _question(
    team_id: str, route: str, policy: RoutePolicy, request: ChatCompletionRequest
) -> Question | None:
    """The request's last message under a key that ignores its filler words.

    Everything else the exact key covers is in this key too, so the same question under another
    system prompt, after other turns, on another route or for another team is another key.
    """
    last = request.messages[-1]
    text = _message_text(last)
    if last.role != "user" or (words := telling_words(text)) is None:
        return None
    canonical = _canonical(route, policy, request)
    canonical["request"]["messages"][-1]["content"] = words
    return Question(f"cache:m:{{{team_id}}}:{_digest(canonical)}", text)


def _message_text(message: ChatMessage) -> str:
    if isinstance(message.content, list):
        return "\n".join(str(part.get("text", "")) for part in message.content)
    return message.content or ""


def _canonical(route: str, policy: RoutePolicy, request: ChatCompletionRequest) -> dict[str, Any]:
    return {
        "route": route,
        "routing": policy.model_dump(mode="json", include=set(_ROUTING_FIELDS)),
        "request": request.model_dump(
            mode="json", exclude_none=True, exclude={"stream", "stream_options"}
        ),
    }


def _digest(canonical: dict[str, Any]) -> str:
    return hashlib.sha256(orjson.dumps(canonical, option=orjson.OPT_SORT_KEYS)).hexdigest()


class CachedAnswer(BaseModel):
    """An answer as kept in the cache: what is needed to serve it again, in either form."""

    model_config = ConfigDict(frozen=True)

    model: str
    provider: str
    content: str
    # What the provider reported for this answer; a replay reports the same size.
    usage: TokenUsage
    # What the answer cost when it was made; a hit records it as saved.
    cost_micro_inr: int = Field(ge=0)

    def encode(self) -> bytes:
        return orjson.dumps(self.model_dump(mode="json"))

    @classmethod
    def decode(cls, data: bytes | str) -> Self:
        return cls.model_validate_json(data)

    def to_completion(self, completion_id: str, created: int) -> dict[str, Any]:
        return {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": self.model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": self.content},
                    "finish_reason": "stop",
                }
            ],
            "usage": self.usage.to_openai(),
        }

    def to_chunks(
        self, completion_id: str, created: int, *, include_usage: bool
    ) -> Iterator[dict[str, Any]]:
        """The answer as stream chunks: role, word groups, stop, then usage if asked for."""
        return completion_chunks(
            self.to_completion(completion_id, created), include_usage=include_usage
        )


def completion_chunks(
    completion: dict[str, Any], *, include_usage: bool
) -> Iterator[dict[str, Any]]:
    """A finished single-choice completion as the chunks a live stream would have sent: role,
    content in word groups, tool calls, the finish reason, then usage if asked for."""
    choice = completion["choices"][0]
    message = choice.get("message") or {}
    # Some OpenAI-compatible providers leave out the id or creation time.
    envelope = {
        "id": completion.get("id", ""),
        "object": "chat.completion.chunk",
        "created": completion.get("created", 0),
        "model": completion.get("model", ""),
    }

    def chunk(delta: dict[str, Any], finish_reason: str | None = None) -> dict[str, Any]:
        return {
            **envelope,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }

    yield chunk({"role": "assistant", "content": ""})
    for group in _word_groups(message.get("content") or ""):
        yield chunk({"content": group})
    if tool_calls := message.get("tool_calls"):
        yield chunk(
            {"tool_calls": [{"index": index, **call} for index, call in enumerate(tool_calls)]}
        )
    yield chunk({}, choice.get("finish_reason") or "stop")
    if include_usage and completion.get("usage"):
        yield {**envelope, "choices": [], "usage": completion["usage"]}


class AnswerRecorder:
    """Collects the answer of one request while it is served, then says whether to keep it.

    Only a complete, plain text answer is kept: one choice, `finish_reason` "stop", no tool
    calls, some content, and usage reported by the provider (so the stream was not cut short).
    Recording stops once the answer outgrows `max_chars`, so memory stays bounded.
    """

    def __init__(self, max_chars: int) -> None:
        self._max_chars = max_chars
        self._parts: list[str] = []
        self._chars = 0
        self._model = ""
        self._finish_reason: str | None = None
        self._is_keepable = True

    def record_completion(self, body: dict[str, Any]) -> None:
        self._model = body.get("model") or ""
        choices = body.get("choices") or []
        if len(choices) != 1:
            self._is_keepable = False
            return
        message = choices[0].get("message") or {}
        if message.get("tool_calls"):
            self._is_keepable = False
        self._append(message.get("content"))
        self._finish_reason = choices[0].get("finish_reason")

    def record_chunk(self, chunk: dict[str, Any]) -> None:
        self._model = self._model or chunk.get("model") or ""
        for choice in chunk.get("choices") or ():
            delta = choice.get("delta") or {}
            if choice.get("index", 0) != 0 or delta.get("tool_calls"):
                self._is_keepable = False
            self._append(delta.get("content"))
            if finish_reason := choice.get("finish_reason"):
                self._finish_reason = finish_reason

    def answer(self, deployment: DeploymentConfig, metered: MeteredUsage) -> CachedAnswer | None:
        content = "".join(self._parts)
        if not (
            self._is_keepable
            and self._finish_reason == "stop"
            and content.strip()
            and not metered.is_estimated
        ):
            return None
        return CachedAnswer(
            model=self._model or deployment.model_id,
            provider=deployment.provider,
            content=content,
            usage=metered.usage,
            cost_micro_inr=metered.cost_micro_inr,
        )

    def _append(self, text: object) -> None:
        if not self._is_keepable or not isinstance(text, str) or not text:
            return
        self._chars += len(text)
        if self._chars > self._max_chars:
            self._is_keepable = False
            self._parts.clear()
            return
        self._parts.append(text)


def _word_groups(text: str) -> Iterator[str]:
    group = ""
    for piece in _WORD_BOUNDARY.split(text):
        group += piece
        if len(group) >= REPLAY_CHUNK_CHARS:
            yield group
            group = ""
    if group:
        yield group
