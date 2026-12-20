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
JOINED_TEXT = [SRI, f"{SRI} ලංකා", YANSAYA, f"ක්{ZWNJ}ෂ", "Dev \U0001f469\u200d\U0001f4bb", "Plain text"]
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


@pytest.mark.parametrize("text", HIDDEN_TEXT)
def test_hidden_characters_are_refused_by_checked_fields(text: str) -> None:
    for parse, field in ((parse_takedown_reason, "reason"), (parse_genre_name, "name")):
        with pytest.raises(ValidationError) as error:
            parse(text)
        assert error.value.field == field
    assert sanitize_display_name(text) is None
