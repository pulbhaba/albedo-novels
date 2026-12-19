"""Core tests for novel metadata, derived figures, and the public catalog."""
from __future__ import annotations

from itertools import count

import pytest

from albedo_novels_core.application import (
    ChapterMetadataUseCases,
    CreateNovelCommand,
    ListNovelsQuery,
    NovelUseCases,
    UpdateNovelCommand,
    ValidationError,
)
from albedo_novels_core.domain.metadata import (
    DEFAULT_GENRES,
    parse_completion_status,
    parse_cover_url,
    parse_genre_slugs,
    parse_synopsis,
    parse_tags,
)
from albedo_novels_core.domain.models import (
    MAX_DISPLAY_NAME_LENGTH,
    ChapterContent,
    CompletionStatus,
    LibraryEntry,
    NovelStatus,
    UserContext,
    UserId,
    sanitize_display_name,
)
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryContentStorage,
    InMemoryLibraryRepository,
    InMemoryNovelRepository,
)

from catalog_fixtures import (
    CATALOG_CASES,
    catalog_chapters,
    catalog_favorites,
    catalog_novels,
    list_query,
)


class SequentialClock:
    def __init__(self) -> None:
        self._ticks = count(1)

    def utcnow_iso(self) -> str:
        return f"2026-09-01T00:00:{next(self._ticks):02d}+00:00"


class SequentialIds:
    def __init__(self) -> None:
        self._ids = count(1)

    def new_id(self) -> str:
        return f"id-{next(self._ids)}"


EDITOR = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}), {"name": "  Ash Vale "})
EDITOR_WITHOUT_NAME = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
READER = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))


def _world():
    novels = InMemoryNovelRepository()
    chapters = InMemoryChapterRepository()
    library = InMemoryLibraryRepository()
    content = InMemoryContentStorage()
    clock = SequentialClock()
    ids = SequentialIds()
    return (
        NovelUseCases(novels, library, ids, clock, chapters=chapters),
        ChapterMetadataUseCases(novels, chapters, ids, content=content, clock=clock),
        content,
        library,
    )


# Validators -----------------------------------------------------------------


def test_tags_are_trimmed_lowercased_and_deduplicated_in_order() -> None:
    assert parse_tags(["  Slow  Burn ", "Dragons", "slow burn", "DRAGONS"]) == ("slow burn", "dragons")
    assert parse_tags(None) == ()


@pytest.mark.parametrize(
    "value",
    [
        "dragons",
        [1],
        [" "],
        ["x" * 31],
        [f"tag-{index}" for index in range(11)],
    ],
)
def test_invalid_tags_are_rejected(value: object) -> None:
    with pytest.raises(ValidationError) as error:
        parse_tags(value)
    assert error.value.field == "tags"


def test_genre_slugs_are_limited_to_three_distinct_slugs() -> None:
    assert parse_genre_slugs(["Fantasy", "fantasy", "mystery"]) == ("fantasy", "mystery")
    with pytest.raises(ValidationError):
        parse_genre_slugs(["fantasy", "mystery", "horror", "drama"])
    with pytest.raises(ValidationError):
        parse_genre_slugs("fantasy")


@pytest.mark.parametrize(
    "value",
    [
        "ftp://covers.example/a.png",
        "covers.example/a.png",
        "https://",
        3,
        "https://x/" + "a" * 500,
        "https://user:pass@covers.example/a.png",
        "https://trusted.example@evil.example/a.png",
        "https://covers.example/a\x00.png",
        "https://covers.example/\u202ea.png",
        "https://covers.example/\u200ba.png",
        "https://[covers.example/a.png",
    ],
)
def test_invalid_cover_urls_are_rejected(value: object) -> None:
    with pytest.raises(ValidationError) as error:
        parse_cover_url(value)
    assert error.value.field == "coverUrl"


def test_cover_url_accepts_http_and_https_and_blank_clears() -> None:
    assert parse_cover_url(" https://covers.example/a.png ") == "https://covers.example/a.png"
    assert parse_cover_url("http://covers.example/a.png") == "http://covers.example/a.png"
    assert parse_cover_url("") is None
    assert parse_cover_url(None) is None


def test_synopsis_and_completion_status_rules() -> None:
    assert parse_synopsis(None) == ""
    assert parse_synopsis("  Plain text.  ") == "Plain text."
    assert parse_synopsis("x" * 5000) == "x" * 5000
    with pytest.raises(ValidationError):
        parse_synopsis("x" * 5001)
    assert parse_completion_status("hiatus") is CompletionStatus.HIATUS
    with pytest.raises(ValidationError):
        parse_completion_status("finished")


# Use cases -------------------------------------------------------------------


def test_create_stores_metadata_and_the_author_name_from_the_token() -> None:
    novels, _, _, _ = _world()

    created = novels.create_novel(
        EDITOR,
        CreateNovelCommand(
            "Dragon Ledger",
            EDITOR.user_id,
            synopsis="A ledger of dragons.",
            cover_url="https://covers.example/dragon.png",
            genres=("fantasy", "adventure"),
            tags=("dragons",),
            completion_status=CompletionStatus.COMPLETED,
        ),
    )

    novel = created.novel
    assert novel.author_name == "Ash Vale"
    assert novel.synopsis == "A ledger of dragons."
    assert novel.cover_url == "https://covers.example/dragon.png"
    assert novel.genres == ("fantasy", "adventure")
    assert novel.tags == ("dragons",)
    assert novel.completion_status is CompletionStatus.COMPLETED
    assert created.stats.chapter_count == 0


def test_author_name_falls_back_to_the_subject_and_is_refreshed_on_update() -> None:
    novels, _, _, _ = _world()

    created = novels.create_novel(EDITOR_WITHOUT_NAME, CreateNovelCommand("Untitled", EDITOR.user_id)).novel
    updated = novels.update_manuscript(EDITOR, created.id, UpdateNovelCommand(synopsis="Now with a pen name.")).novel

    assert created.author_name == "author-1"
    assert updated.author_name == "Ash Vale"
    assert updated.title == "Untitled"


def test_unknown_genres_are_rejected_on_create_update_and_catalog_filter() -> None:
    novels, _, _, _ = _world()
    created = novels.create_novel(EDITOR, CreateNovelCommand("Title", EDITOR.user_id)).novel

    with pytest.raises(ValidationError) as create_error:
        novels.create_novel(EDITOR, CreateNovelCommand("Title", EDITOR.user_id, genres=("space-opera",)))
    with pytest.raises(ValidationError) as update_error:
        novels.update_manuscript(EDITOR, created.id, UpdateNovelCommand(genres=("space-opera",)))
    with pytest.raises(ValidationError) as filter_error:
        novels.list_novels(READER, ListNovelsQuery(genre="space-opera"))

    assert create_error.value.field == "genres"
    assert update_error.value.field == "genres"
    assert filter_error.value.field == "genre"


def test_update_replaces_only_the_given_fields() -> None:
    novels, _, _, _ = _world()
    created = novels.create_novel(
        EDITOR,
        CreateNovelCommand("Title", EDITOR.user_id, isbn="978-1", cover_url="https://c.example/a.png", tags=("one",)),
    ).novel

    kept = novels.update_manuscript(EDITOR, created.id, UpdateNovelCommand(genres=("drama",))).novel
    cleared = novels.update_manuscript(
        EDITOR, created.id, UpdateNovelCommand(cover_url=None, update_cover_url=True, tags=())
    ).novel

    assert (kept.isbn, kept.cover_url, kept.tags, kept.genres) == ("9781", "https://c.example/a.png", ("one",), ("drama",))
    assert (cleared.cover_url, cleared.tags, cleared.genres) == (None, (), ("drama",))


def test_publishing_chapters_derives_counts_and_bumps_the_novel_update_time() -> None:
    novels, chapters, content, library = _world()
    created = novels.create_novel(EDITOR, CreateNovelCommand("Title", EDITOR.user_id)).novel
    first = chapters.create_chapter(EDITOR, created.id, "One")
    second = chapters.create_chapter(EDITOR, created.id, "Two")
    chapters.create_chapter(EDITOR, created.id, "Three")
    for chapter in (first, second):
        content.save(ChapterContent(created.id, chapter.chapter_id, 1, "Text", "2026-09-01", EDITOR.user_id))

    published_first = chapters.publish_chapter(EDITOR, created.id, first.chapter_id)
    after_first = novels.get_manuscript(EDITOR, created.id)
    published_second = chapters.publish_chapter(EDITOR, created.id, second.chapter_id)
    after_second = novels.get_manuscript(EDITOR, created.id)
    library.save(LibraryEntry(READER.user_id, created.id, "2026-09-02"))
    public = novels.get_novel(READER, created.id)

    assert after_first.novel.status is NovelStatus.PUBLISHED
    assert after_first.novel.updated_at == published_first.published_at
    # Publishing into an already published novel still counts as an update.
    assert after_second.novel.updated_at == published_second.published_at > after_first.novel.updated_at
    assert after_second.stats.chapter_count == 3
    assert after_second.stats.published_chapter_count == 2
    assert after_second.stats.draft_chapter_count == 1
    assert after_second.stats.latest_chapter_published_at == published_second.published_at
    assert public.stats.favorite_count == 1
    assert public.stats.published_chapter_count == 2


def test_list_manuscripts_and_library_carry_figures() -> None:
    novels, chapters, content, library = _world()
    created = novels.create_novel(EDITOR, CreateNovelCommand("Title", EDITOR.user_id)).novel
    chapter = chapters.create_chapter(EDITOR, created.id, "One")
    content.save(ChapterContent(created.id, chapter.chapter_id, 1, "Text", "2026-09-01", EDITOR.user_id))
    chapters.publish_chapter(EDITOR, created.id, chapter.chapter_id)
    novels.add_favorite(READER, created.id)

    manuscripts = novels.list_manuscripts(EDITOR, ListNovelsQuery())
    favorites = novels.list_library(READER)

    assert manuscripts.items[0].stats.published_chapter_count == 1
    assert favorites[0].summary.stats.favorite_count == 1


def test_genres_are_readable_by_any_signed_in_user() -> None:
    novels, _, _, _ = _world()

    genres = novels.list_genres(UserContext(UserId("admin"), frozenset({"ROLE_ADMIN"})))

    assert genres == list(DEFAULT_GENRES)
    assert len(genres) == 18


# Catalog ---------------------------------------------------------------------


def _catalog_use_cases() -> NovelUseCases:
    return NovelUseCases(
        InMemoryNovelRepository(catalog_novels()),
        InMemoryLibraryRepository(catalog_favorites()),
        SequentialIds(),
        SequentialClock(),
        chapters=InMemoryChapterRepository(catalog_chapters()),
    )


@pytest.mark.parametrize(("params", "expected", "total"), CATALOG_CASES)
def test_catalog_search_filter_sort_and_paging(params: dict[str, str], expected: list[str], total: int) -> None:
    page = _catalog_use_cases().list_novels(READER, list_query(params))

    assert [item.novel.id for item in page.items] == expected
    assert page.total == total


def test_catalog_items_carry_reader_figures() -> None:
    page = _catalog_use_cases().list_novels(READER, list_query({"q": "dragon"}))

    stats = page.items[0].stats
    assert stats.published_chapter_count == 2
    assert stats.draft_chapter_count == 1
    assert stats.latest_chapter_published_at == "2026-05-01T00:00:00+00:00"
    assert stats.favorite_count == 3


# Pen names from the token -----------------------------------------------------

UNSAFE_NAMES = [
    "x" * 300,
    "x" * (MAX_DISPLAY_NAME_LENGTH + 1),
    "Ash \u202eelaV",
    "Ash\u2066Vale\u2069",
    "Ash\u200bVale",
    "Ash\u200eVale",
    "\ufeffAsh",
    "Ash\x00Vale",
    "Ash\nVale\x07",
    "\u200dAsh",
    "Ash \u200d Vale",
    "   ",
    42,
]


@pytest.mark.parametrize("claim", UNSAFE_NAMES)
def test_unsafe_name_claims_are_rejected(claim: object) -> None:
    assert sanitize_display_name(claim) is None


def test_name_claims_are_trimmed_collapsed_and_may_join_emoji() -> None:
    assert sanitize_display_name("  Ash   Vale ") == "Ash Vale"
    assert sanitize_display_name("x" * MAX_DISPLAY_NAME_LENGTH) == "x" * MAX_DISPLAY_NAME_LENGTH
    assert sanitize_display_name("Dev \U0001f469\u200d\U0001f4bb") == "Dev \U0001f469\u200d\U0001f4bb"


@pytest.mark.parametrize("claim", ["x" * 300, "Ash \u202eelaV"])
def test_unsafe_name_claim_falls_back_to_the_subject_on_create_and_update(claim: str) -> None:
    novels, _, _, _ = _world()
    editor = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}), {"name": claim})

    created = novels.create_novel(editor, CreateNovelCommand("Title", editor.user_id)).novel
    updated = novels.update_manuscript(editor, created.id, UpdateNovelCommand(title="Renamed")).novel

    assert created.author_name == "author-1"
    assert updated.author_name == "author-1"
