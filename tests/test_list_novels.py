"""Tests for the public book listing use case."""
from __future__ import annotations

from albedo_novels_core.application import ListNovelsQuery, NovelUseCases
from albedo_novels_core.domain.catalog import CatalogSort
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterId,
    ChapterStatus,
    LibraryEntry,
    Novel,
    NovelId,
    NovelStatus,
    UserContext,
    UserId,
)
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryLibraryRepository,
    InMemoryNovelRepository,
)
from albedo_novels_infrastructure.persistence.seeded_novel_dao import SeededNovel, SeededNovelDao


class FixedClock:
    def utcnow_iso(self) -> str:
        return "2026-08-07T00:00:00+00:00"


class FixedIds:
    def new_id(self) -> str:
        return "unused"


def _novel(novel_id: str, status: NovelStatus = NovelStatus.PUBLISHED) -> Novel:
    return Novel(
        id=NovelId(novel_id),
        title=novel_id,
        author_id=UserId("author-1"),
        status=status,
        created_at="2026-08-01T00:00:00+00:00",
        updated_at="2026-08-01T00:00:00+00:00",
    )


def _chapter(novel_id: str, status: ChapterStatus = ChapterStatus.PUBLISHED) -> Chapter:
    return Chapter(NovelId(novel_id), ChapterId(f"{novel_id}-chapter"), "Opening", 1, status)


READER = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))


def _use_cases() -> NovelUseCases:
    novels = InMemoryNovelRepository([
        _novel("novel-popular"),
        _novel("novel-b"),
        _novel("novel-a"),
        _novel("novel-draft", NovelStatus.DRAFT),
        _novel("novel-empty"),
        _novel("novel-draft-chapter"),
    ])
    chapters = InMemoryChapterRepository([
        _chapter("novel-popular"),
        _chapter("novel-b"),
        _chapter("novel-a"),
        _chapter("novel-draft"),
        _chapter("novel-draft-chapter", ChapterStatus.DRAFT),
    ])
    library = InMemoryLibraryRepository([
        LibraryEntry(UserId("reader-1"), NovelId("novel-popular"), "2026-08-02"),
        LibraryEntry(UserId("reader-2"), NovelId("novel-popular"), "2026-08-02"),
        LibraryEntry(UserId("reader-1"), NovelId("novel-b"), "2026-08-02"),
        *[
            LibraryEntry(UserId(f"draft-reader-{index}"), NovelId("novel-draft"), "2026-08-02")
            for index in range(5)
        ],
        LibraryEntry(UserId("empty-reader"), NovelId("novel-empty"), "2026-08-02"),
    ])
    return NovelUseCases(novels, library, FixedIds(), FixedClock(), chapters=chapters)


def test_public_listing_excludes_hidden_books_and_orders_by_popularity() -> None:
    page = _use_cases().list_novels(READER, ListNovelsQuery(limit=10, offset=0, sort=CatalogSort.POPULAR))

    assert page.total == 3
    assert [item.novel.id for item in page.items] == ["novel-popular", "novel-b", "novel-a"]
    assert page.items[0].novel.status is NovelStatus.PUBLISHED
    assert [item.stats.favorite_count for item in page.items] == [2, 1, 0]


def test_public_listing_paginates_after_visibility_and_popularity_filtering() -> None:
    use_cases = _use_cases()

    page = use_cases.list_novels(READER, ListNovelsQuery(limit=1, offset=2, sort=CatalogSort.POPULAR))

    assert page.total == 3
    assert page.limit == 1
    assert page.offset == 2
    assert [item.novel.id for item in page.items] == ["novel-a"]


def test_public_listing_uses_default_limit_and_clamps_bounds() -> None:
    use_cases = _use_cases()

    default_page = use_cases.list_novels(READER, ListNovelsQuery(limit=0, offset=-3))
    clamped_page = use_cases.list_novels(READER, ListNovelsQuery(limit=10_000, offset=0))

    assert default_page.limit == 20
    assert default_page.offset == 0
    assert clamped_page.limit == 100


def test_seeded_dao_round_trips_save_and_get() -> None:
    dao = SeededNovelDao(seeds=())
    novel = _novel("novel-xyz", NovelStatus.DRAFT)

    saved = dao.save(novel)

    assert saved.id == "novel-xyz"
    assert dao.get(NovelId("novel-xyz")) == novel
    assert dao.count_all() == 1


def test_seeded_dao_count_and_list_are_consistent() -> None:
    seeds = (
        SeededNovel("a", "A", "u", NovelStatus.DRAFT, "2026-01-01", "2026-01-01"),
        SeededNovel("b", "B", "u", NovelStatus.PUBLISHED, "2026-02-01", "2026-02-01"),
    )

    dao = SeededNovelDao(seeds=seeds)

    assert dao.count_all() == 2
    assert [novel.id for novel in dao.list_all(limit=10, offset=0)] == ["b", "a"]
    assert dao.list_published()[0].id == "b"
    assert [novel.id for novel in dao.list_by_author(UserId("u"))] == ["b", "a"]
