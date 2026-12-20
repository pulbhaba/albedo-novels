"""Hidden-character rules shared by every validated text field."""
from __future__ import annotations

import pytest

from albedo_novels_core.application import ValidationError
from albedo_novels_core.domain.metadata import parse_genre_name, parse_tags, parse_takedown_reason, parse_title
from albedo_novels_core.domain.models import sanitize_display_name
from albedo_novels_core.domain.text import has_disallowed_character


ZWJ = "\u200d"
ZWNJ = "\u200c"
# "ශ්‍රී": the joiner after the al-lakuna forms the rakaransaya.
SRI = f"ශ්{ZWJ}රී"
# The yansaya form, as in "ව්‍යාපාරය".
YANSAYA = f"ව්{ZWJ}යාපාරය"
# Malayalam old-style chillu: NA + virama + ZWJ at the end of a word.
CHILLU = "അവന\u0d4d\u200d പോയി"
# Kannada explicit half form at the end of the text.
KANNADA_HALF = "ಕ\u0ccd\u200d"
# Devanagari virama + ZWNJ + ZWJ.
DEVANAGARI_PAIR = "क\u094d\u200c\u200dष"
JOINED_TEXT = [
    SRI,
    f"{SRI} ලංකා",
    YANSAYA,
    f"ක්{ZWNJ}ෂ",
    CHILLU,
    KANNADA_HALF,
    DEVANAGARI_PAIR,
    "می\u200cخواهم",
    "Dev \U0001f469\u200d\U0001f4bb",
    # Emoji with VS16 before the joiner: heart on fire, rainbow flag.
    "\u2764\ufe0f\u200d\U0001f525",
    "\U0001f3f3\ufe0f\u200d\U0001f308",
    "Plain text",
]
HIDDEN_TEXT = [
    f"{ZWJ}{SRI}",
    f"{SRI}{ZWJ}",
    f"{ZWNJ}ශ",
    ZWJ,
    ZWNJ,
    f"ශ් {ZWJ} රී",
    f"ශ්{ZWJ}{ZWJ}රී",
    f"ශ්{ZWJ}\u202eරී",
    "a\u202eb",
    "a\u200bb",
    "a\u2066b\u2069",
    "\ufeffa",
    "a\x00b",
    # Joiners after a virama still need something before them.
    f"{ZWJ}\u094dक",
    f"क\u094d{ZWJ}{ZWJ}",
    f"क\u094d{ZWJ}{ZWNJ}",
    # Invisible fillers and standalone variation selectors are not visible neighbours.
    f"\u3164{ZWJ}\u3164",
    f"\u115f{ZWJ}a",
    f"a{ZWJ}\u1160",
    f"\uffa0{ZWNJ}a",
    f"\u2800{ZWJ}\u2800",
    f"a\u034f{ZWJ}b",
    f"a{ZWJ}\ufe0f",
    f"\ufe0f{ZWJ}a",
    f"a {ZWJ}\ufe0fb",
    # Other hidden characters.
    "a\u2060b",
    "a\u200eb",
    "a\u200fb",
    "a\u061cb",
    "a\u00adb",
    "a\U000e0041b",
    "\U0001f3f4\U000e0067\U000e007f",
    f"a\u2060{ZWJ}b",
]


@pytest.mark.parametrize("text", JOINED_TEXT)
def test_joiners_between_visible_characters_are_allowed(text: str) -> None:
    assert not has_disallowed_character(text)


@pytest.mark.parametrize("text", HIDDEN_TEXT)
def test_stray_joiners_and_other_hidden_characters_are_refused(text: str) -> None:
    assert has_disallowed_character(text)


def test_allowed_characters_are_accepted_only_where_a_field_allows_them() -> None:
    assert has_disallowed_character("a\nb")
    assert not has_disallowed_character("a\nb", allowed="\n")


@pytest.mark.parametrize("text", JOINED_TEXT)
def test_every_text_field_keeps_joiners(text: str) -> None:
    assert parse_takedown_reason(text) == text
    assert parse_genre_name(text) == text
    assert sanitize_display_name(text) == text
    assert parse_title(text) == text
    assert parse_tags([text]) == (text.lower(),)


def test_takedown_reason_keeps_joiners_across_line_breaks() -> None:
    reason = f"{SRI}\r\n\t{YANSAYA}"
    assert parse_takedown_reason(reason) == reason


@pytest.mark.parametrize(
    "reason",
    [
        f"a\t{ZWJ}b",
        f"a{ZWJ}\tb",
        f"a\n{ZWNJ}b",
        f"a{ZWJ}\r\nb",
        "a\u2028b",
        "a\u2029b",
        "a\ue000b",
        "a\U0010fffdb",
        "a\u0378b",
    ],
)
def test_takedown_reason_refuses_joiners_beside_line_breaks_and_other_hidden_characters(reason: str) -> None:
    with pytest.raises(ValidationError) as error:
        parse_takedown_reason(reason)
    assert error.value.field == "reason"


@pytest.mark.parametrize("text", HIDDEN_TEXT)
def test_hidden_characters_are_refused_by_checked_fields(text: str) -> None:
    for parse, field in ((parse_takedown_reason, "reason"), (parse_genre_name, "name")):
        with pytest.raises(ValidationError) as error:
            parse(text)
        assert error.value.field == field
    assert sanitize_display_name(text) is None
