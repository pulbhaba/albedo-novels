"""Shared rules for hidden characters in user-supplied text.

Control and format characters can hide or reorder text (bidi overrides and
isolates, zero-width spaces, the byte-order mark), so validated fields refuse
them. The zero-width joiner (U+200D) and non-joiner (U+200C) are also format
characters, but many scripts need them inside ordinary words: Sinhala writes
"ශ්‍රී" with a joiner after the al-lakuna, Malayalam writes old-style chillu
letters as a virama and a joiner at the end of a word, and emoji sequences use
the joiner too.

A joiner is accepted when it is not the first character and either:

- the character before it is a virama (canonical combining class 9), or it is
  a ZWJ directly after a ZWNJ that follows a virama; whatever comes next; or
- it sits between two visible characters.

Every other joiner is refused: at the start or end of the text, next to
whitespace, or next to another hidden character.
"""
from __future__ import annotations

from collections.abc import Collection
import unicodedata


ZERO_WIDTH_NON_JOINER = "\u200c"
ZERO_WIDTH_JOINER = "\u200d"
JOINERS = frozenset({ZERO_WIDTH_NON_JOINER, ZERO_WIDTH_JOINER})

# Control, format, surrogate, private-use, and unassigned code points, plus
# line and paragraph separators.
HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})

# Default-ignorable or blank characters outside the C and Z categories: they
# draw nothing, so they never count as a visible neighbour of a joiner.
INVISIBLE_FILLERS = frozenset({
    "\u034f",  # COMBINING GRAPHEME JOINER
    "\u115f",  # HANGUL CHOSEONG FILLER
    "\u1160",  # HANGUL JUNGSEONG FILLER
    "\u2800",  # BRAILLE PATTERN BLANK
    "\u3164",  # HANGUL FILLER
    "\uffa0",  # HALFWIDTH HANGUL FILLER
})

_VIRAMA_COMBINING_CLASS = 9


def is_variation_selector(character: str) -> bool:
    code = ord(character)
    return 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF or 0x180B <= code <= 0x180D or code == 0x180F


def is_visible_at(text: str, index: int) -> bool:
    """True when ``text[index]`` draws something: a letter, mark, number, punctuation, or symbol.

    Whitespace, hidden characters, and invisible fillers are not visible. A
    variation selector is visible only when it modifies a visible character,
    so an emoji with VS16 can still be joined.
    """
    if not 0 <= index < len(text):
        return False
    character = text[index]
    if character.isspace() or unicodedata.category(character)[0] in {"C", "Z"} or character in INVISIBLE_FILLERS:
        return False
    if is_variation_selector(character):
        return index > 0 and not is_variation_selector(text[index - 1]) and is_visible_at(text, index - 1)
    return True


def _is_virama(character: str) -> bool:
    return unicodedata.combining(character) == _VIRAMA_COMBINING_CLASS


def is_joining(text: str, index: int) -> bool:
    """True when ``text[index]`` is a ZWJ or ZWNJ that the shared joiner rule accepts."""
    if text[index] not in JOINERS or index == 0:
        return False
    previous = text[index - 1]
    if _is_virama(previous):
        return True
    if text[index] == ZERO_WIDTH_JOINER and previous == ZERO_WIDTH_NON_JOINER and index >= 2 and _is_virama(text[index - 2]):
        return True
    return is_visible_at(text, index - 1) and is_visible_at(text, index + 1)


def has_disallowed_character(
    text: str,
    categories: Collection[str] = HIDDEN_CATEGORIES,
    allowed: Collection[str] = (),
) -> bool:
    """True when ``text`` has a character in ``categories`` that is not allowed.

    ``allowed`` lists characters a field accepts anyway, such as line breaks
    and tabs in a multi-line reason. Joiners that meet the joiner rule are
    always accepted.
    """
    return any(
        unicodedata.category(character) in categories
        and character not in allowed
        and not is_joining(text, index)
        for index, character in enumerate(text)
    )
