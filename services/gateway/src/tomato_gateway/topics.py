"""Blocked topics, keyword layer: a request whose user text names a team's blocked topic, as a
whole word or phrase, is refused before anything else happens to it."""

import re
import unicodedata
from collections.abc import Iterable, Iterator
from functools import lru_cache
from typing import Final

import ahocorasick

from tomato_gateway.schemas import ChatCompletionRequest

_DEVANAGARI_DIGITS: Final = str.maketrans("०१२३४५६७८९", "0123456789")
# Runs of anything that is not part of a word become one space. Python's `\w` does not cover
# the vowel signs of Indic scripts, so the Devanagari-to-Sinhala blocks count as word
# characters as a whole, except the danda sentence marks (U+0964, U+0965).
_SEPARATORS: Final = re.compile(r"(?:[\u0964\u0965]|(?![\u0900-\u0DFF])[\W_])+")
# One automaton per distinct topic list; a team's topics change rarely and are shared by
# all its requests, so this keeps building off the hot path for all but the first request.
_MATCHER_CACHE_SIZE: Final = 1_024


def normalise_text(text: str) -> str:
    """Case-folded words separated by single spaces, so matching ignores case and punctuation."""
    folded = unicodedata.normalize("NFKC", text).casefold().translate(_DEVANAGARI_DIGITS)
    return _SEPARATORS.sub(" ", folded).strip()


class TopicMatcher:
    """Finds the first blocked topic in a text in one pass, whatever the number of topics.

    Topics and text are padded with spaces, so a topic only matches whole words: "art" does
    not match "start". Each topic is also matched with a plural `s` or `es`.
    """

    def __init__(self, topics: Iterable[str]) -> None:
        self._automaton = ahocorasick.Automaton()
        for topic in topics:
            if not (normal := normalise_text(topic)):
                continue
            for variant in (normal, f"{normal}s", f"{normal}es"):
                key = f" {variant} "
                if key not in self._automaton:
                    self._automaton.add_word(key, topic)
        self._is_empty = len(self._automaton) == 0
        if not self._is_empty:
            self._automaton.make_automaton()

    def find(self, texts: Iterable[str]) -> str | None:
        """The first blocked topic named in any of the texts, as the team wrote it."""
        if self._is_empty:
            return None
        for text in texts:
            for _end, topic in self._automaton.iter(f" {normalise_text(text)} "):
                return str(topic)
        return None


@lru_cache(maxsize=_MATCHER_CACHE_SIZE)
def topic_matcher(topics: tuple[str, ...]) -> TopicMatcher:
    return TopicMatcher(topics)


def find_blocked_topic(request: ChatCompletionRequest, topics: tuple[str, ...]) -> str | None:
    """The blocked topic a request is about, or None.

    Only user turns are checked: a team's own system prompt often names what it forbids
    ("never discuss politics"), and checking it would block every request of that team.
    """
    if not topics:
        return None
    return topic_matcher(topics).find(_user_texts(request))


def _user_texts(request: ChatCompletionRequest) -> Iterator[str]:
    for message in request.messages:
        if message.role != "user":
            continue
        if isinstance(message.content, str):
            yield message.content
        elif message.content:
            for part in message.content:
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    yield part["text"]
