"""Core reader navigation and reading progress with in-memory adapters."""
from __future__ import annotations

import pytest

from dataclasses import replace

from albedo_novels_core.application import SaveDraftCommand, backfill_published_word_counts
from albedo_novels_core.domain.models import Chapter, LibraryEntry, ReadingProgress
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryContentStorage,
    InMemoryLibraryRepository,
    InMemoryNovelRepository,
    InMemoryReadingProgressRepository,
)

import reading_fixtures as scenarios
from reading_fixtures import INVALID_PROGRESS, READER, ReadingWorld


class CountingChapters(InMemoryChapterRepository):
    def __init__(self) -> None:
        super().__init__()
        self.writes = 0

    def save(self, chapter: Chapter) -> Chapter:
        self.writes += 1
        return super().save(chapter)

    def initialize_versions(self, *args: object) -> bool:
        self.writes += 1
        return super().initialize_versions(*args)  # type: ignore[arg-type]


class CountingProgress(InMemoryReadingProgressRepository):
    def __init__(self) -> None:
        super().__init__()
        self.writes = 0

    def save(self, progress: ReadingProgress) -> ReadingProgress:
        self.writes += 1
        return super().save(progress)

    def delete_by_novel(self, *args: object) -> None:
        self.writes += 1
        super().delete_by_novel(*args)  # type: ignore[arg-type]

    def delete_by_chapter(self, *args: object) -> None:
        self.writes += 1
        super().delete_by_chapter(*args)  # type: ignore[arg-type]


class CountingLibrary(InMemoryLibraryRepository):
    def __init__(self) -> None:
        super().__init__()
        self.writes = 0

    def save(self, entry: LibraryEntry) -> LibraryEntry:
        self.writes += 1
        return super().save(entry)


def _world() -> ReadingWorld:
    return ReadingWorld(
        InMemoryNovelRepository(),
        CountingChapters(),
        InMemoryContentStorage(),
        CountingLibrary(),
        CountingProgress(),
    )


@pytest.fixture
def world() -> ReadingWorld:
    return _world()


def test_numbering_skips_drafts(world: ReadingWorld) -> None:
    scenarios.check_numbering_skips_drafts(world)


def test_numbering_follows_reorder_unpublish_and_delete(world: ReadingWorld) -> None:
    scenarios.check_numbering_follows_reorder_unpublish_and_delete(world)


def test_reader_word_counts_ignore_unpublished_edits(world: ReadingWorld) -> None:
    scenarios.check_reader_word_counts_ignore_unpublished_edits(world)


def test_progress_round_trip_and_reader_views(world: ReadingWorld) -> None:
    scenarios.check_progress_round_trip_and_reader_views(world)


def test_library_reading_states_cover_every_item(world: ReadingWorld) -> None:
    scenarios.check_library_reading_states_cover_every_item(world)


def test_progress_on_an_unpublished_chapter_reads_as_none(world: ReadingWorld) -> None:
    scenarios.check_progress_on_an_unpublished_chapter_reads_as_none(world)


def test_progress_is_deleted_with_its_chapter_and_novel(world: ReadingWorld) -> None:
    scenarios.check_progress_is_deleted_with_its_chapter_and_novel(world)


def test_progress_requires_a_published_chapter_of_a_visible_novel(world: ReadingWorld) -> None:
    scenarios.check_progress_requires_a_published_chapter_of_a_visible_novel(world)


@pytest.mark.parametrize(("chapter_id", "position", "field"), INVALID_PROGRESS)
def test_progress_validation(world: ReadingWorld, chapter_id: object, position: object, field: str) -> None:
    scenarios.check_progress_validation(world, chapter_id, position, field)


def test_progress_requires_the_user_role(world: ReadingWorld) -> None:
    scenarios.check_progress_requires_the_user_role(world)


def test_reader_reads_issue_no_writes(world: ReadingWorld) -> None:
    serial = world.serial()
    world.novels.add_favorite(READER, serial.novel_id)
    world.save(serial.novel_id, serial.b, 0.5)
    writes = (world.chapter_repo.writes, world.progress.writes, world.library.writes)

    world.chapters.list_chapters(READER, serial.novel_id)
    world.drafts.get_published(READER, serial.novel_id, serial.b)
    world.novels.get_progress(READER, serial.novel_id)
    world.novels.get_novel_detail(READER, serial.novel_id)
    world.novels.list_library(READER)

    assert (world.chapter_repo.writes, world.progress.writes, world.library.writes) == writes


def test_progress_save_writes_exactly_one_row(world: ReadingWorld) -> None:
    serial = world.serial()
    before = world.progress.writes

    world.save(serial.novel_id, serial.a, 0.1)

    assert world.progress.writes == before + 1


def test_use_cases_without_progress_storage_still_serve_reader_views() -> None:
    world = ReadingWorld(
        InMemoryNovelRepository(),
        InMemoryChapterRepository(),
        InMemoryContentStorage(),
        InMemoryLibraryRepository(),
        None,
    )
    serial = world.serial()
    world.novels.add_favorite(READER, serial.novel_id)

    item = world.library_item(serial.novel_id)
    assert (item.reading.progress, item.reading.unread_chapter_count) == (None, 3)
    assert world.novels.get_novel_detail(READER, serial.novel_id).in_library
    with pytest.raises(RuntimeError):
        world.save(serial.novel_id, serial.a)


def test_unstored_published_word_counts_are_derived_on_read_and_backfilled_once(world: ReadingWorld) -> None:
    serial = world.serial()
    world.drafts.save_draft(scenarios.OWNER, serial.novel_id, serial.b, SaveDraftCommand("An unpublished edit with more words"))
    for chapter_id in (serial.a, serial.b):
        stored = world.chapter_repo.get(serial.novel_id, chapter_id)
        InMemoryChapterRepository.save(world.chapter_repo, replace(stored, published_word_count=None))
    writes = world.chapter_repo.writes

    listed = {item.chapter_id: item.word_count for item in world.chapters.list_chapters(READER, serial.novel_id)}

    assert (listed[serial.a], listed[serial.b]) == (4, 4)
    assert world.chapter_repo.writes == writes
    assert backfill_published_word_counts(world.chapter_repo, world.content) == 2
    assert backfill_published_word_counts(world.chapter_repo, world.content) == 0
    assert world.chapter_repo.get(serial.novel_id, serial.b).published_word_count == 4
    assert not world.chapter_repo.initialize_published_word_count(serial.novel_id, serial.b, 99)
    assert not world.chapter_repo.initialize_published_word_count(serial.novel_id, serial.d1, 99)
