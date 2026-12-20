"""Validation and normalization rules for novel metadata.

Each ``parse_*`` function accepts a decoded JSON value and returns the
normalized domain value, or raises :class:`ValidationError` naming the field.
"""
from __future__ import annotations

from collections.abc import Sequence
import re
import unicodedata
from urllib.parse import urlsplit

from albedo_novels_core.domain.models import CompletionStatus, Genre
from albedo_novels_core.domain.text import has_disallowed_character


MAX_TITLE_LENGTH = 255
MAX_ISBN_LENGTH = 32
MAX_SYNOPSIS_LENGTH = 5000
MAX_COVER_URL_LENGTH = 500
MAX_GENRES = 3
MAX_TAGS = 10
MAX_TAG_LENGTH = 30


class ValidationError(ValueError):
    """A request value breaks a domain rule; ``field`` names the input."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


# The initial genre catalogue. The SQL seed migration and the in-memory genre
# repository both start from this list; administrators manage it afterwards.
DEFAULT_GENRES: tuple[Genre, ...] = (
    Genre("fantasy", "Fantasy"),
    Genre("sci-fi", "Science Fiction"),
    Genre("romance", "Romance"),
    Genre("mystery", "Mystery"),
    Genre("thriller", "Thriller"),
    Genre("horror", "Horror"),
    Genre("adventure", "Adventure"),
    Genre("action", "Action"),
    Genre("comedy", "Comedy"),
    Genre("drama", "Drama"),
    Genre("slice-of-life", "Slice of Life"),
    Genre("historical", "Historical"),
    Genre("litrpg", "LitRPG"),
    Genre("cultivation", "Cultivation"),
    Genre("school-life", "School Life"),
    Genre("isekai", "Isekai"),
    Genre("poetry", "Poetry"),
    Genre("non-fiction", "Non-fiction"),
)


def parse_title(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("title", "title is required and must be a non-empty string.")
    if len(value) > MAX_TITLE_LENGTH:
        raise ValidationError("title", f"title must be {MAX_TITLE_LENGTH} characters or fewer.")
    return value


def parse_isbn(value: object) -> str | None:
    """ISBN is optional: null or blank means the novel has none."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value.strip()) > MAX_ISBN_LENGTH:
        raise ValidationError("isbn", f"isbn must be null or a string of {MAX_ISBN_LENGTH} characters or fewer.")
    return value.strip() or None


def parse_synopsis(value: object) -> str:
    """Plain-text synopsis; null means empty."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError("synopsis", "synopsis must be a string.")
    synopsis = value.strip()
    if len(synopsis) > MAX_SYNOPSIS_LENGTH:
        raise ValidationError("synopsis", f"synopsis must be {MAX_SYNOPSIS_LENGTH} characters or fewer.")
    return synopsis


def parse_cover_url(value: object) -> str | None:
    """Optional absolute http(s) URL; null or blank clears it."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError("coverUrl", "coverUrl must be null or a string.")
    url = value.strip()
    if not url:
        return None
    if len(url) > MAX_COVER_URL_LENGTH:
        raise ValidationError("coverUrl", f"coverUrl must be {MAX_COVER_URL_LENGTH} characters or fewer.")
    if any(character.isspace() or unicodedata.category(character)[0] == "C" for character in url):
        raise ValidationError("coverUrl", "coverUrl must not contain whitespace, control, or format characters.")
    try:
        parts = urlsplit(url)
        has_userinfo = parts.username is not None or parts.password is not None
        hostname = parts.hostname
    except ValueError:
        raise ValidationError("coverUrl", "coverUrl must be an absolute http or https URL.") from None
    if parts.scheme.lower() not in {"http", "https"} or not hostname:
        raise ValidationError("coverUrl", "coverUrl must be an absolute http or https URL.")
    if has_userinfo or "@" in parts.netloc:
        raise ValidationError("coverUrl", "coverUrl must not contain a user name or password.")
    return url


def parse_genre_slugs(value: object) -> tuple[str, ...]:
    """Shape check for a genre list: up to three distinct slugs, order kept."""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValidationError("genres", "genres must be a list of genre slugs.")
    slugs = _dedupe(item.strip().lower() for item in value)
    if any(not slug for slug in slugs):
        raise ValidationError("genres", "genres must not contain blank slugs.")
    if len(slugs) > MAX_GENRES:
        raise ValidationError("genres", f"genres must contain at most {MAX_GENRES} genres.")
    return slugs


def require_known_genres(slugs: Sequence[str], genres: Sequence[Genre], field: str = "genres") -> None:
    known = {genre.slug for genre in genres}
    unknown = [slug for slug in slugs if slug not in known]
    if unknown:
        raise ValidationError(field, f"Unknown genre: {unknown[0]}.")


def parse_tags(value: object) -> tuple[str, ...]:
    """Free-text tags: trimmed, lower-cased, de-duplicated, order kept."""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValidationError("tags", "tags must be a list of strings.")
    tags = _dedupe(" ".join(item.split()).lower() for item in value)
    if any(not tag for tag in tags):
        raise ValidationError("tags", "tags must not be blank.")
    if any(len(tag) > MAX_TAG_LENGTH for tag in tags):
        raise ValidationError("tags", f"each tag must be {MAX_TAG_LENGTH} characters or fewer.")
    if len(tags) > MAX_TAGS:
        raise ValidationError("tags", f"tags must contain at most {MAX_TAGS} tags.")
    return tags


def parse_completion_status(value: object, field: str = "completionStatus") -> CompletionStatus:
    allowed = ", ".join(status.value for status in CompletionStatus)
    if not isinstance(value, str):
        raise ValidationError(field, f"{field} must be one of: {allowed}.")
    try:
        return CompletionStatus(value)
    except ValueError:
        raise ValidationError(field, f"{field} must be one of: {allowed}.") from None


MAX_CHAPTER_ID_LENGTH = 255


def parse_chapter_id(value: object, field: str = "chapterId") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(field, f"{field} is required and must be a non-empty string.")
    if len(value) > MAX_CHAPTER_ID_LENGTH:
        raise ValidationError(field, f"{field} must be {MAX_CHAPTER_ID_LENGTH} characters or fewer.")
    return value


def parse_reading_position(value: object, field: str = "position") -> float | None:
    """A scroll fraction within a chapter: a number from 0 to 1, or ``None``."""
    if value is None:
        return None
    # bool is an int subclass; NaN fails every comparison, so the range check rejects it.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise ValidationError(field, f"{field} must be a number from 0 to 1, or null.")
    return float(value)


MAX_GENRE_SLUG_LENGTH = 40
MAX_GENRE_NAME_LENGTH = 60
_GENRE_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def parse_genre_slug(value: object, field: str = "slug") -> str:
    """A new genre's slug: lower-case words of letters and digits joined by single hyphens."""
    if not isinstance(value, str) or not _GENRE_SLUG.fullmatch(value.strip()):
        raise ValidationError(
            field,
            f"{field} must be lower-case letters and digits in words joined by single hyphens, "
            "for example science-fiction.",
        )
    slug = value.strip()
    if len(slug) > MAX_GENRE_SLUG_LENGTH:
        raise ValidationError(field, f"{field} must be {MAX_GENRE_SLUG_LENGTH} characters or fewer.")
    return slug


def parse_genre_name(value: object, field: str = "name") -> str:
    """A genre's display name: whitespace collapsed, 1 to 60 characters, no control or format characters.

    A zero-width joiner or non-joiner between two visible characters is kept, so
    scripts such as Sinhala can be written.
    """
    if not isinstance(value, str):
        raise ValidationError(field, f"{field} is required and must be a non-empty string.")
    name = " ".join(value.split())
    if not name:
        raise ValidationError(field, f"{field} is required and must be a non-empty string.")
    if len(name) > MAX_GENRE_NAME_LENGTH:
        raise ValidationError(field, f"{field} must be {MAX_GENRE_NAME_LENGTH} characters or fewer.")
    if has_disallowed_character(name):
        raise ValidationError(field, f"{field} must not contain control or format characters.")
    return name


MAX_TAKEDOWN_REASON_LENGTH = 500


def parse_takedown_reason(value: object, field: str = "reason") -> str:
    """Why a novel was taken down: trimmed, 1 to 500 characters; line breaks are kept.

    Other control and format characters are refused, except a zero-width joiner
    or non-joiner between two visible characters.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(field, f"{field} is required and must be a non-empty string.")
    reason = value.strip()
    if len(reason) > MAX_TAKEDOWN_REASON_LENGTH:
        raise ValidationError(field, f"{field} must be {MAX_TAKEDOWN_REASON_LENGTH} characters or fewer.")
    if has_disallowed_character(reason, categories={"Cc", "Cf"}, allowed="\r\n\t"):
        raise ValidationError(field, f"{field} must not contain control or format characters other than line breaks and tabs.")
    return reason


def _dedupe(values) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for value in values:
        seen.setdefault(value, None)
    return tuple(seen)
