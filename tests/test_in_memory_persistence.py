"""Contract tests for the in-memory persistence adapters."""
from __future__ import annotations

import dataclasses

import pytest

from albedo_novels_core.application import DuplicateIsbnError
from albedo_novels_core.domain.models import Chapter, ChapterId, ChapterStatus, LibraryEntry, Novel, NovelId, NovelStatus, UserId, normalize_isbn
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryLibraryRepository,
    InMemoryNovelRepository,
)
from albedo_novels_infrastructure.persistence.seeded_novel_dao import (
    SeededNovelDao,
    seeded_chapter_id,
    seeded_chapters,
    seeded_content,
)


def _novel(
    novel_id: str,
    created_at: str,
    *,
    author_id: str = "author-1",
    status: NovelStatus = NovelStatus.DRAFT,
) -> Novel:
    return Novel(
        id=NovelId(novel_id),
        title=novel_id,
        author_id=UserId(author_id),
        status=status,
        created_at=created_at,
        updated_at=created_at,
    )


def test_novel_repository_matches_port_behavior_and_ordering() -> None:
    repository = InMemoryNovelRepository(
        [
            _novel("novel-b", "2026-01-02", status=NovelStatus.PUBLISHED),
            _novel("novel-a", "2026-01-02", status=NovelStatus.PUBLISHED),
            _novel("novel-c", "2026-01-03", author_id="author-2"),
        ]
    )

    assert [novel.id for novel in repository.list_all(10, 0)] == [
        NovelId("novel-c"),
        NovelId("novel-a"),
        NovelId("novel-b"),
    ]
    assert [novel.id for novel in repository.list_published()] == [
        NovelId("novel-a"),
        NovelId("novel-b"),
    ]
    assert [novel.id for novel in repository.list_by_author(UserId("author-1"))] == [
        NovelId("novel-a"),
        NovelId("novel-b"),
    ]
    assert repository.count_all() == 3

    replacement = _novel("novel-b", "2026-01-04", status=NovelStatus.PUBLISHED)
    assert repository.save(replacement) is replacement
    assert repository.get(NovelId("novel-b")) is replacement


def test_library_repository_is_idempotent_and_orders_entries() -> None:
    repository = InMemoryLibraryRepository()
    first = LibraryEntry(UserId("reader-1"), NovelId("novel-b"), "2026-01-02")
    second = LibraryEntry(UserId("reader-1"), NovelId("novel-a"), "2026-01-02")
    replacement = LibraryEntry(UserId("reader-1"), NovelId("novel-b"), "2026-01-03")

    assert repository.save(first) == first
    assert repository.save(second) == second
    assert repository.save(replacement) == first
    assert repository.list_by_user(UserId("reader-1")) == [second, first]

    repository.delete(UserId("reader-1"), NovelId("novel-a"))
    assert repository.list_by_user(UserId("reader-1")) == [first]
    assert repository.count_by_novel(NovelId("novel-b")) == 1


def test_repository_instances_do_not_share_state() -> None:
    first = InMemoryNovelRepository([_novel("novel-1", "2026-01-01")])
    second = InMemoryNovelRepository()

    assert first.get(NovelId("novel-1")) is not None
    assert second.get(NovelId("novel-1")) is None


def test_chapter_repository_round_trips_publication_state() -> None:
    repository = InMemoryChapterRepository()
    chapter = Chapter(NovelId("novel-1"), ChapterId("chapter-1"), "Opening", 1, ChapterStatus.PUBLISHED)

    assert repository.save(chapter) == chapter
    assert repository.list_by_novel(NovelId("novel-1")) == [chapter]


@pytest.mark.parametrize(
    "repository_factory",
    [InMemoryNovelRepository, lambda: SeededNovelDao(seeds=())],
    ids=["in-memory", "seeded"],
)
def test_novel_repositories_enforce_unique_optional_isbn(repository_factory) -> None:
    repository = repository_factory()
    first = dataclasses.replace(_novel("novel-1", "2026-01-01"), isbn="978-1")
    repository.save(first)
    repository.save(_novel("novel-2", "2026-01-02"))
    repository.save(_novel("novel-3", "2026-01-03"))

    with pytest.raises(DuplicateIsbnError):
        repository.save(dataclasses.replace(_novel("novel-4", "2026-01-04"), isbn="978-1"))
    with pytest.raises(DuplicateIsbnError):
        repository.save(dataclasses.replace(_novel("novel-2", "2026-01-02"), isbn="978-1"))

    # Re-saving a novel with its own ISBN is not a conflict.
    assert repository.save(dataclasses.replace(first, title="Renamed")).title == "Renamed"
    assert repository.get(NovelId("novel-4")) is None
    assert repository.get(NovelId("novel-2")).isbn is None


def test_chapter_repository_keys_chapters_by_chapter_id_like_sql() -> None:
    repository = InMemoryChapterRepository()
    repository.save(Chapter(NovelId("novel-1"), ChapterId("chapter-1"), "Opening", 1))
    moved = Chapter(NovelId("novel-2"), ChapterId("chapter-1"), "Moved", 1)

    repository.save(moved)

    assert repository.list_by_novel(NovelId("novel-1")) == []
    assert repository.list_by_novel(NovelId("novel-2")) == [moved]


def test_seeded_published_chapters_have_unique_ids_and_content() -> None:
    chapters = seeded_chapters()
    content = seeded_content()
    published = [novel for novel in SeededNovelDao().list_published()]

    seeded = [chapter for novel in published for chapter in chapters.list_by_novel(novel.id)]
    assert len(seeded) == len(published)
    assert len({chapter.chapter_id for chapter in seeded}) == len(seeded)
    for novel in published:
        latest = content.get_latest(novel.id, seeded_chapter_id(novel.id))
        assert latest is not None and latest.body


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("978-0-306-40615-7", "9780306406157"),
        (" 0 306 40615 x ", "030640615X"),
        ("0-306-40615-X", "030640615X"),
        ("  ", None),
        (None, None),
    ],
)
def test_isbn_normalization(raw: str | None, expected: str | None) -> None:
    assert normalize_isbn(raw) == expected


@pytest.mark.parametrize(
    "repository_factory",
    [InMemoryNovelRepository, lambda: SeededNovelDao(seeds=())],
    ids=["in-memory", "seeded"],
)
def test_novel_repositories_compare_isbns_in_normalized_form(repository_factory) -> None:
    repository = repository_factory()
    repository.save(dataclasses.replace(_novel("novel-1", "2026-01-01"), isbn="030640615X"))

    with pytest.raises(DuplicateIsbnError):
        repository.save(dataclasses.replace(_novel("novel-2", "2026-01-02"), isbn="0-306-40615-x"))
