"""Finds Indian personal data (phone, email, Aadhaar, PAN) in text and replaces it with typed,
numbered placeholders such as `[PHONE_1]`. Placeholders are never turned back into values."""

import re
from collections import Counter
from enum import StrEnum
from typing import Final


class PiiType(StrEnum):
    PHONE = "phone"
    EMAIL = "email"
    AADHAAR = "aadhaar"
    PAN = "pan"


# Devanagari digits are matched as ASCII digits. One character maps to one character, so
# match positions in the translated text are positions in the original text too.
_DEVANAGARI_DIGITS: Final = str.maketrans("०१२३४५६७८९", "0123456789")

# One alternation, one pass over the text. Digit patterns must not touch a letter, digit,
# `+` or `-` on either side, so IDs such as ORD-9876543210 and longer digit runs are left
# alone; `[^\W_]` is "a letter or digit", so an underscore does not shield a number.
# Aadhaar is tried before phone: a 12-digit number is never read as a phone number.
_PATTERN: Final = re.compile(
    r"(?P<email>(?<![\w.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})"
    r"|(?P<aadhaar>(?<![^\W_])(?<![+-])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![^\W_])(?!-))"
    r"|(?P<phone>(?<![^\W_])(?<![+-])(?:(?:\+91|91|0)[ -]?)?[6-9](?:[ -]?\d){9}(?![^\W_])(?!-))"
    # The 4th letter of a PAN is the holder type (person, company, trust, ...).
    r"|(?P<pan>(?<![^\W_])(?i:[A-Z]{3}[PCHFATBLJG][A-Z]\d{4}[A-Z])(?![^\W_]))"
)
_PHONE: Final = re.compile(r"(?:(?:\+91|91|0)[ -]?)?[6-9](?:[ -]?\d){9}")
_NON_DIGITS: Final = re.compile(r"\D")

# Verhoeff checksum tables (dihedral group D5): multiplication, permutation.
_VERHOEFF_D: Final = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P: Final = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def verhoeff_is_valid(digits: str) -> bool:
    """True when the last digit is the Verhoeff check digit of the others (Aadhaar uses it)."""
    check = 0
    for position, digit in enumerate(reversed(digits)):
        check = _VERHOEFF_D[check][_VERHOEFF_P[position % 8][int(digit)]]
    return check == 0


class PiiRedactor:
    """Replaces personal data with placeholders.

    Use one instance per request: the same value then keeps one placeholder across every
    field and turn, numbered by first appearance, so a conversation redacts the same way on
    every request. Values are compared in a normal form, so `98765 43210` and
    `+91-9876543210` are one number.
    """

    def __init__(self) -> None:
        self._placeholders: dict[tuple[PiiType, str], str] = {}
        self._issued: Counter[PiiType] = Counter()

    @property
    def counts(self) -> dict[PiiType, int]:
        """Distinct values found so far, by type."""
        return dict(self._issued)

    def redact(self, text: str) -> str:
        matched = _PATTERN.finditer(text.translate(_DEVANAGARI_DIGITS))
        pieces: list[str] = []
        end = 0
        for match in matched:
            found = self._classify(match)
            if found is None:
                continue
            pieces.append(text[end : match.start()])
            pieces.append(self._placeholder(*found))
            end = match.end()
        if not pieces:
            return text
        pieces.append(text[end:])
        return "".join(pieces)

    def _placeholder(self, pii_type: PiiType, normal_form: str) -> str:
        key = (pii_type, normal_form)
        placeholder = self._placeholders.get(key)
        if placeholder is None:
            self._issued[pii_type] += 1
            placeholder = f"[{pii_type.upper()}_{self._issued[pii_type]}]"
            self._placeholders[key] = placeholder
        return placeholder

    @staticmethod
    def _classify(match: re.Match[str]) -> tuple[PiiType, str] | None:
        """The type and normal form of a match, or None when it is not personal data."""
        value = match.group()
        if match.lastgroup == "email":
            return PiiType.EMAIL, value.lower()
        if match.lastgroup == "pan":
            return PiiType.PAN, value.upper()
        digits = _NON_DIGITS.sub("", value)
        if match.lastgroup == "aadhaar":
            if verhoeff_is_valid(digits):
                return PiiType.AADHAAR, digits
            # Not an Aadhaar, but 91 + a mobile number has the same length.
            if not _PHONE.fullmatch(value):
                return None
        return PiiType.PHONE, digits[-10:]


def redact_text(text: str) -> str:
    """Redact one standalone text, numbering its placeholders on their own."""
    return PiiRedactor().redact(text)
