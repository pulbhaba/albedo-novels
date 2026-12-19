"""Reader navigation and reading-progress scenarios shared by the in-memory and SQL tests.

Each scenario takes a :class:`ReadingWorld` built from one set of adapters,
so the port-backed reference queries and the SQL aggregate queries are held
to the same expectations.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import count
from typing import Any

import pytest

from albedo_novels_core.application import (
    ChapterContentUseCases,
    ChapterMetadataUseCases,
    CreateNovelCommand,
    ForbiddenError,
    NotFoundError,
    NovelUseCases,
    SaveDraftCommand,
    SaveProgressCommand,
    ValidationError,
)
from albedo_novels_core.domain.models import ChapterId, NovelId, UserContext, UserId, count_words


OWNER = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
READER = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))
OTHER_READER = UserContext(UserId("reader-2"), frozenset({"ROLE_USER"}))


class TickingClock:
    def __init__(self) -> None:
        self._seconds = count(1)

    def utcnow_iso(self) -> str:
        return f"2026-12-20T00:00:{next(self._seconds):02d}+00:00"


class SequentialIds:
    def __init__(self) -> None:
        self._next = count(1)

    def new_id(self) -> str:
        return f"id-{next(self._next)}"


@dataclass
class Serial:
    """A published novel whose drafts sit between its published chapters.

    Display order: A (published), D1 (draft), B (published), D2 (draft), C (published).
    """

    novel_id: NovelId
    a: ChapterId
    d1: ChapterId
    b: ChapterId
    d2: ChapterId
    c: ChapterId


class ReadingWorld:
    def __init__(
        self,
        novels: Any,
        chapters: Any,
        content: Any,
        library: Any,
        progress: Any,
        queries: Any = None,
        reading: Any = None,
        genres: Any = None,
        uow: Any = None,
    ) -> None:
        self.novel_repo = novels
        self.chapter_repo = chapters
        self.content = content
        self.library = library
        self.progress = progress
        clock = TickingClock()
        ids = SequentialIds()
        self.novels = NovelUseCases(
            novels, library, ids, clock, chapters=chapters, queries=queries, genres=genres,
            content=content, uow=uow, progress=progress, reading=reading,
        )
        self.chapters = ChapterMetadataUseCases(novels, chapters, ids, content, clock, uow, progress=progress)
        self.drafts = ChapterContentUseCases(novels, content, clock, chapters, uow)

    def serial(self, title: str = "Serial") -> Serial:
        novel_id = self.novels.create_novel(OWNER, CreateNovelCommand(title, OWNER.user_id)).novel.id
        created = {
            name: self.chapters.create_chapter(OWNER, novel_id, f"Chapter {name}", f"Text of {name} here").chapter_id
            for name in ("a", "d1", "b", "d2", "c")
        }
        for name in ("a", "b", "c"):
            self.chapters.publish_chapter(OWNER, novel_id, created[name])
        return Serial(novel_id, **created)

    def numbers(self, novel_id: NovelId) -> list[tuple[ChapterId, int]]:
        return [(item.chapter_id, item.number) for item in self.chapters.list_chapters(READER, novel_id)]

    def navigation(self, novel_id: NovelId, chapter_id: ChapterId) -> tuple[Any, ...]:
        chapter = self.drafts.get_published(READER, novel_id, chapter_id)
        return (
            chapter.number,
            chapter.previous_chapter_id,
            chapter.next_chapter_id,
            chapter.total_published_chapters,
        )

    def save(self, novel_id: NovelId, chapter_id: str, position: float | None = None, user: UserContext = READER):
        return self.novels.save_progress(user, novel_id, SaveProgressCommand(chapter_id, position))

    def library_item(self, novel_id: NovelId, user: UserContext = READER):
        return next(item for item in self.novels.list_library(user) if item.novel.id == novel_id)


def check_numbering_skips_drafts(world: ReadingWorld) -> None:
    s = world.serial()

    assert world.numbers(s.novel_id) == [(s.a, 1), (s.b, 2), (s.c, 3)]
    assert world.navigation(s.novel_id, s.a) == (1, None, s.b, 3)
    assert world.navigation(s.novel_id, s.b) == (2, s.a, s.c, 3)
    assert world.navigation(s.novel_id, s.c) == (3, s.b, None, 3)
    reader_view = world.drafts.get_published(READER, s.novel_id, s.b)
    assert (reader_view.novel_title, reader_view.chapter.display_order) == ("Serial", 3)
    listed = world.chapters.list_chapters(READER, s.novel_id)
    assert [item.chapter.word_count for item in listed] == [4, 4, 4]
    assert all(item.chapter.published_at and item.chapter.last_published_at for item in listed)


def check_numbering_follows_reorder_unpublish_and_delete(world: ReadingWorld) -> None:
    s = world.serial()

    world.chapters.reorder_chapters(OWNER, s.novel_id, [s.c, s.d1, s.a, s.d2, s.b])
    assert world.numbers(s.novel_id) == [(s.c, 1), (s.a, 2), (s.b, 3)]
    assert world.navigation(s.novel_id, s.b) == (3, s.a, None, 3)

    world.chapters.unpublish_chapter(OWNER, s.novel_id, s.a)
    assert world.numbers(s.novel_id) == [(s.c, 1), (s.b, 2)]
    assert world.navigation(s.novel_id, s.b) == (2, s.c, None, 2)

    world.chapters.publish_chapter(OWNER, s.novel_id, s.d1)
    assert world.numbers(s.novel_id) == [(s.c, 1), (s.d1, 2), (s.b, 3)]

    world.chapters.delete_chapter(OWNER, s.novel_id, s.d1)
    assert world.numbers(s.novel_id) == [(s.c, 1), (s.b, 2)]
    assert world.navigation(s.novel_id, s.c) == (1, None, s.b, 2)


def check_reader_word_counts_ignore_unpublished_edits(world: ReadingWorld) -> None:
    s = world.serial()

    def reader_counts() -> tuple[int, int]:
        listed = next(item for item in world.chapters.list_chapters(READER, s.novel_id) if item.chapter_id == s.b)
        content = world.drafts.get_published(READER, s.novel_id, s.b)
        return listed.word_count, count_words(content.content.body)

    world.drafts.save_draft(OWNER, s.novel_id, s.b, SaveDraftCommand("A much longer unpublished edit of chapter b"))

    assert reader_counts() == (4, 4)
    manuscript = next(item for item in world.chapters.list_manuscript_chapters(OWNER, s.novel_id) if item.chapter_id == s.b)
    assert (manuscript.word_count, manuscript.has_unpublished_changes) == (8, True)

    world.chapters.publish_chapter(OWNER, s.novel_id, s.b)
    assert reader_counts() == (8, 8)

    world.chapters.unpublish_chapter(OWNER, s.novel_id, s.b)
    assert world.chapter_repo.get(s.novel_id, s.b).published_word_count is None
    world.drafts.save_draft(OWNER, s.novel_id, s.b, SaveDraftCommand("Short again"))
    world.chapters.publish_chapter(OWNER, s.novel_id, s.b)
    assert reader_counts() == (2, 2)


def check_progress_round_trip_and_reader_views(world: ReadingWorld) -> None:
    s = world.serial()
    world.novels.add_favorite(READER, s.novel_id)

    before = world.library_item(s.novel_id)
    assert before.reading.progress is None
    assert before.reading.unread_chapter_count == 3
    latest = before.reading.latest_chapter
    assert (latest.chapter_id, latest.number, latest.title) == (s.c, 3, "Chapter c")
    assert latest.published_at is not None
    with pytest.raises(NotFoundError):
        world.novels.get_progress(READER, s.novel_id)
    detail = world.novels.get_novel_detail(READER, s.novel_id)
    assert (detail.in_library, detail.progress) == (True, None)

    saved = world.save(s.novel_id, s.b, 0.25)

    assert (saved.progress.chapter_id, saved.chapter_number, saved.progress.position) == (s.b, 2, 0.25)
    assert (saved.progress.novel_id, saved.progress.user_id) == (s.novel_id, READER.user_id)
    assert world.novels.get_progress(READER, s.novel_id) == saved
    item = world.library_item(s.novel_id)
    assert (item.reading.progress, item.reading.unread_chapter_count) == (saved, 1)
    assert world.novels.get_novel_detail(READER, s.novel_id).progress == saved

    # Last write wins, including moving back; an omitted position is stored as null.
    moved = world.save(s.novel_id, s.a)
    assert (moved.progress.chapter_id, moved.chapter_number, moved.progress.position) == (s.a, 1, None)
    assert moved.progress.updated_at > saved.progress.updated_at
    assert world.library_item(s.novel_id).reading.unread_chapter_count == 2
    world.save(s.novel_id, s.c, 1)
    assert world.library_item(s.novel_id).reading.unread_chapter_count == 0

    # Progress is per user; another reader's library and detail are unaffected.
    with pytest.raises(NotFoundError):
        world.novels.get_progress(OTHER_READER, s.novel_id)
    other = world.novels.get_novel_detail(OTHER_READER, s.novel_id)
    assert (other.in_library, other.progress) == (False, None)


def check_library_reading_states_cover_every_item(world: ReadingWorld) -> None:
    first = world.serial("First")
    second = world.serial("Second")
    world.novels.add_favorite(READER, first.novel_id)
    world.novels.add_favorite(READER, second.novel_id)
    world.save(second.novel_id, second.a, 0.5)

    items = {item.novel.title: item.reading for item in world.novels.list_library(READER)}

    assert items["First"].progress is None
    assert items["First"].unread_chapter_count == 3
    assert items["Second"].progress.chapter_number == 1
    assert items["Second"].unread_chapter_count == 2
    assert items["First"].latest_chapter.chapter_id == first.c
    assert items["Second"].latest_chapter.chapter_id == second.c


def check_progress_on_an_unpublished_chapter_reads_as_none(world: ReadingWorld) -> None:
    s = world.serial()
    world.novels.add_favorite(READER, s.novel_id)
    world.save(s.novel_id, s.b, 0.5)

    world.chapters.unpublish_chapter(OWNER, s.novel_id, s.b)

    with pytest.raises(NotFoundError):
        world.novels.get_progress(READER, s.novel_id)
    item = world.library_item(s.novel_id)
    assert (item.reading.progress, item.reading.unread_chapter_count) == (None, 2)
    assert world.novels.get_novel_detail(READER, s.novel_id).progress is None
    # The row is kept: republishing the chapter brings the progress back.
    assert world.progress.get(READER.user_id, s.novel_id) is not None
    world.chapters.publish_chapter(OWNER, s.novel_id, s.b)
    restored = world.novels.get_progress(READER, s.novel_id)
    assert (restored.progress.chapter_id, restored.chapter_number, restored.progress.position) == (s.b, 2, 0.5)


def check_progress_is_deleted_with_its_chapter_and_novel(world: ReadingWorld) -> None:
    s = world.serial()
    kept = world.serial("Kept")
    world.save(s.novel_id, s.b, 0.5)
    world.save(s.novel_id, s.c, user=OTHER_READER)
    world.save(kept.novel_id, kept.a)

    world.chapters.delete_chapter(OWNER, s.novel_id, s.b)

    assert world.progress.get(READER.user_id, s.novel_id) is None
    assert world.novels.get_progress(OTHER_READER, s.novel_id).chapter_number == 2

    world.novels.delete_manuscript(OWNER, s.novel_id)

    assert world.progress.get(OTHER_READER.user_id, s.novel_id) is None
    assert world.novels.get_progress(READER, kept.novel_id).progress.chapter_id == kept.a


def check_progress_requires_a_published_chapter_of_a_visible_novel(world: ReadingWorld) -> None:
    s = world.serial()
    other = world.serial("Other")
    hidden = world.novels.create_novel(OWNER, CreateNovelCommand("Hidden", OWNER.user_id)).novel.id
    hidden_chapter = world.chapters.create_chapter(OWNER, hidden, "Draft", "Words").chapter_id

    for novel_id, chapter_id in (
        (s.novel_id, s.d1),
        (s.novel_id, "missing"),
        (s.novel_id, other.a),
        (hidden, hidden_chapter),
        (NovelId("missing"), s.a),
    ):
        with pytest.raises(NotFoundError):
            world.save(novel_id, chapter_id)
    for novel_id in (hidden, NovelId("missing")):
        with pytest.raises(NotFoundError):
            world.novels.get_progress(READER, novel_id)
    assert world.progress.get(READER.user_id, s.novel_id) is None


INVALID_PROGRESS = [
    ("", None, "chapterId"),
    ("  ", None, "chapterId"),
    (None, None, "chapterId"),
    ("x" * 256, None, "chapterId"),
    ("c", -0.01, "position"),
    ("c", 1.5, "position"),
    ("c", True, "position"),
    ("c", "0.5", "position"),
    ("c", float("nan"), "position"),
    ("c", float("inf"), "position"),
    ("c", 10**400, "position"),
]


def check_progress_validation(world: ReadingWorld, chapter_id: object, position: object, field: str) -> None:
    s = world.serial()

    with pytest.raises(ValidationError) as raised:
        world.novels.save_progress(READER, s.novel_id, SaveProgressCommand(chapter_id, position))  # type: ignore[arg-type]

    assert raised.value.field == field


def check_progress_requires_the_user_role(world: ReadingWorld) -> None:
    s = world.serial()
    for roles in ({"ROLE_EDITOR"}, {"ROLE_ADMIN"}, set()):
        user = UserContext(UserId("reader-1"), frozenset(roles))
        with pytest.raises(ForbiddenError):
            world.novels.save_progress(user, s.novel_id, SaveProgressCommand(s.a))
        with pytest.raises(ForbiddenError):
            world.novels.get_progress(user, s.novel_id)
        with pytest.raises(ForbiddenError):
            world.novels.get_novel_detail(user, s.novel_id)
