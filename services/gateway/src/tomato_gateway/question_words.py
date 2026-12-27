"""The words that decide what a question asks, for the meaning layer of the response cache.

Embeddings alone cannot tell look-alikes apart: "fly from Delhi to Mumbai" and "fly from Mumbai
to Delhi" score 0.999, higher than most true rewordings (measured in `docs/M4_PLAN.md` §8). So
two questions may share an answer only if the same telling words come in the same order, and the
embedding then judges the rest of the wording.

The rule is safe by default: only the words listed here may differ. Names, numbers, negations
and any word of a language without a list must be the same.
"""

import re
import unicodedata
from typing import Final

# Longer texts are rarely the same question asked again; the cap also bounds the work.
MAX_QUESTION_CHARS: Final = 2_000

_DEVANAGARI_DIGITS: Final = str.maketrans("०१२३४५६७८९’", "0123456789'")  # noqa: RUF001 - typed apostrophe
_THOUSANDS: Final = re.compile(r"(?<=\d),(?=\d)")
# Rewritten before splitting into words, in this order.
_PHRASES: Final = tuple(
    (re.compile(pattern), replacement)
    for pattern, replacement in (
        (r"\bcan't\b|\bcannot\b", "can not"),
        (r"\bwon't\b", "will not"),
        (r"n't\b", " not"),
        (r"'ll\b", " will"),
        (r"'(?:s|re|m|ve|d)\b", " "),
        # Politeness and "now" add nothing at either end of a question.
        (r"^\W*(?:(?:hi|hello|hey|please|kindly|namaste)\b\W*)+|^\W*नमस्ते\W*", ""),
        (r"\b(?:please|thanks|thank you|right now|now|currently)\W*$", ""),
        # "What does it do?" asks for more than "What is it?".
        (r"\bdo(?=\W*$)", "doing"),
        # Ways of asking "what is ...?". Before another question word they add nothing.
        (r"\b(?:(?:can|could|would|will) you )?(?:please )?tell me\b", "what"),
        (r"\bhow much time\b", "how long"),
        (r"\bhow much (?=(?:is|are|does|do)\b)", "what "),
        (r"\bwhich city is the capital\b", "what is the capital"),
        (r"\bcapital city\b", "capital"),
        (r"\bwhich\b", "what"),
        (r"\bwhat (?=(?:what|where|when|who|why|how|if)\b)", ""),
        # Ways of asking "how do I ...?".
        (r"\b(?:what (?:is|are) the|is there an?) (?:way|process|procedure|steps?)\b", "how"),
        (r"\bhow (?:to|(?:do|can|could|would) (?:i|we))\b", "how"),
    )
)
# A decimal number, a word (Indic vowel signs included), a minus sign, or any other symbol
# except sentence punctuation. Symbols count: "10% off" is not "10 off", "C++" is not "C".
_TOKEN: Final = re.compile(
    r"\d+(?:\.\d+)+|(?:(?![\u0964\u0965])[\w\u0900-\u0DFF])+|(?<!\S)-(?=\d)"
    r"|[^\w\s.,?!;:'\"()\[\]{}\u2013\u2014\u2026\u201c\u201d\u0964\u0965-]"
)
# Words a question can gain or lose without asking for something else. "a" is not one of them:
# "vitamin A" is not "a vitamin".
_FILLER: Final = frozenset(
    (
        *("an", "the", "of", "is", "are", "do", "does"),
        # Hindi, then Hindi in Latin letters.
        *("है", "हैं", "हूँ", "का", "की", "के", "मुझे", "कृपया", "जी", "अभी"),
        *("hai", "hain", "ka", "ki", "ke", "mujhe", "ji", "abhi"),
    )
)
# In a question about words ("translate thanks to Hindi") no word is filler.
_ABOUT_WORDS: Final = re.compile(
    r"[\"`\u201c\u201d]|\b(?:translat|mean|spell|defin|pronounc|synonym|opposite|word|matlab)"
    r"|अर्थ|मतलब|अनुवाद|शब्द"
)
_SAME_WORD: Final = {
    "reach": "contact",
    "update": "change",
    "modify": "change",
    "purchase": "buy",
    "price": "cost",
    "fee": "cost",
    "charge": "cost",
}


def telling_words(text: str) -> tuple[str, ...] | None:
    """What the question asks, as its telling words in order; None when it is too long, or has
    no telling word, to be compared safely."""
    if len(text) > MAX_QUESTION_CHARS:
        return None
    normal = unicodedata.normalize("NFKC", text).casefold().translate(_DEVANAGARI_DIGITS)
    normal = _THOUSANDS.sub("", normal)
    if _ABOUT_WORDS.search(normal):
        return tuple(_TOKEN.findall(normal)) or None
    for pattern, replacement in _PHRASES:
        normal = pattern.sub(replacement, normal)
    return tuple(_root(token) for token in _TOKEN.findall(normal) if token not in _FILLER) or None


def _root(word: str) -> str:
    """One form for singular and plural and for a few plain synonyms."""
    if len(word) >= 5 and word.isascii() and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return _SAME_WORD.get(word, word)
