"""Shared rules for hidden characters in user-supplied text.

Control and format characters can hide or reorder text (bidi overrides and
isolates, zero-width spaces, the byte-order mark), so validated fields refuse
them. The zero-width joiner (U+200D) and non-joiner (U+200C) are also format
characters, but many scripts need them inside ordinary words: Sinhala writes
"ශ්‍රී" with a joiner after the al-lakuna, and emoji sequences use the joiner
too. A joiner is therefore allowed when it sits between two visible
characters, and refused at the edges of the text, next to whitespace, or next
to another hidden character.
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


def is_visible(character: str) -> bool:
    """True for a letter, mark, number, punctuation, or symbol."""
    return bool(character) and not character.isspace() and unicodedata.category(character)[0] not in {"C", "Z"}


def is_joining(text: str, index: int) -> bool:
    """True when ``text[index]`` is a ZWJ or ZWNJ between two visible characters."""
    if text[index] not in JOINERS or index == 0 or index + 1 >= len(text):
        return False
    return is_visible(text[index - 1]) and is_visible(text[index + 1])


def has_disallowed_character(
    text: str,
    categories: Collection[str] = HIDDEN_CATEGORIES,
    allowed: Collection[str] = (),
) -> bool:
    """True when ``text`` has a character in ``categories`` that is not allowed.

    ``allowed`` lists characters a field accepts anyway, such as line breaks
    and tabs in a multi-line reason. Joiners between visible characters are
    always accepted.
    """
    return any(
        unicodedata.category(character) in categories
        and character not in allowed
        and not is_joining(text, index)
        for index, character in enumerate(text)
    )
