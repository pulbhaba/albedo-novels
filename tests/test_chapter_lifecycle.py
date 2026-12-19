"""Core chapter lifecycle: drafts, autosave coalescing, publish, unpublish, reorder, delete."""
from __future__ import annotations

from dataclasses import replace
from itertools import count

import pytest

from albedo_novels_core.application import (
    backfill_chapter_versions,
    ChapterContentUseCases,
    ChapterMetadataUseCases,
    ConflictError,
    CreateNovelCommand,
    ForbiddenError,
    NotFoundError,
    NovelUseCases,
    SaveDraftCommand,
    ValidationError,
)
from albedo_novels_core.domain.models import (
    DEFAULT_CHAPTER_TITLE,
    Chapter,
    ChapterContent,
    ChapterId,
    ChapterStatus,
    LibraryEntry,
    NovelId,
    NovelStatus,
    UserContext,
    UserId,
    count_words,
)
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryContentStorage,
    InMemoryLibraryRepository,
    InMemoryNovelRepository,
)


OWNER = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
OTHER_EDITOR = UserContext(UserId("author-2"), frozenset({"ROLE_EDITOR"}))
READER = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))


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


class World:
    def __init__(self) -> None:
        self.novel_repo = InMemoryNovelRepository()
        self.chapter_repo = InMemoryChapterRepository()
        self.content = InMemoryContentStorage()
        self.library = InMemoryLibraryRepository()
        clock = TickingClock()
        ids = SequentialIds()
        self.novels = NovelUseCases(
            self.novel_repo, self.library, ids, clock, chapters=self.chapter_repo, content=self.content
        )
        self.chapters = ChapterMetadataUseCases(self.novel_repo, self.chapter_repo, ids, self.content, clock)
        self.drafts = ChapterContentUseCases(self.novel_repo, self.content, clock, self.chapter_repo)
        self.novel_id = self.novels.create_novel(OWNER, CreateNovelCommand("Serial", OWNER.user_id)).novel.id


@pytest.fixture
def world() -> World:
    return World()


def test_new_chapters_default_their_title_and_start_with_an_empty_draft(world: World) -> None:
    empty = world.chapters.create_chapter(OWNER, world.novel_id)
    written = world.chapters.create_chapter(OWNER, world.novel_id, "Two", "Two words")

    assert (empty.title, empty.display_order, empty.latest_version, empty.word_count) == (DEFAULT_CHAPTER_TITLE, 1, 0, 0)
    assert empty.created_at == empty.updated_at is not None
    assert (empty.published_at, empty.last_published_at, empty.visible_published_version) == (None, None, None)
    draft = world.drafts.get_draft(OWNER, world.novel_id, empty.chapter_id)
    assert (draft.body, draft.chapter.latest_version) == ("", 0)
    assert (written.display_order, written.latest_version, written.word_count) == (2, 1, 2)
    assert world.drafts.get_draft(OWNER, world.novel_id, written.chapter_id).body == "Two words"


def test_autosaves_coalesce_into_one_unpublished_version(world: World) -> None:
    chapter = world.chapters.create_chapter(OWNER, world.novel_id)

    first = world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("One", title="Named"))
    second = world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("One two three"))
    emptied = world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand(""))

    assert (first.chapter.latest_version, second.chapter.latest_version, emptied.chapter.latest_version) == (1, 1, 1)
    assert first.chapter.title == second.chapter.title == "Named"
    assert second.chapter.word_count == 3 and emptied.chapter.word_count == 0
    assert first.chapter.updated_at < second.chapter.updated_at < emptied.chapter.updated_at
    versions = world.drafts.list_manuscript_versions(OWNER, world.novel_id, chapter.chapter_id)
    assert [item.version for item in versions] == [1]
    assert versions[0].created_at == first.chapter.updated_at
    assert versions[0].saved_at == emptied.chapter.updated_at


def test_editing_a_published_chapter_keeps_readers_on_the_published_text(world: World) -> None:
    chapter = world.chapters.create_chapter(OWNER, world.novel_id, "Opening", "Published text")
    published = world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)

    edit = world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("Half-finished"))
    more = world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("Half-finished edit"))

    assert (published.published_version, edit.chapter.latest_version, more.chapter.latest_version) == (1, 2, 2)
    assert more.chapter.has_unpublished_changes
    reader_view = world.drafts.get_published(READER, world.novel_id, chapter.chapter_id)
    assert (reader_view.content.version, reader_view.content.body) == (1, "Published text")

    republished = world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)

    assert (republished.published_version, republished.has_unpublished_changes) == (2, False)
    assert republished.published_at == published.published_at
    assert republished.last_published_at > published.last_published_at
    assert world.drafts.get_published(READER, world.novel_id, chapter.chapter_id).content.body == "Half-finished edit"
    # The next save starts version 3 instead of changing the published version 2.
    after = world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("Next"))
    assert after.chapter.latest_version == 3
    assert world.content.get_version(world.novel_id, chapter.chapter_id, 2).body == "Half-finished edit"


def test_saving_an_unchanged_body_does_not_create_unpublished_changes(world: World) -> None:
    chapter = world.chapters.create_chapter(OWNER, world.novel_id, "Opening", "Text")
    world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)

    saved = world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("Text", title="Renamed"))

    assert (saved.chapter.latest_version, saved.chapter.has_unpublished_changes, saved.chapter.title) == (1, False, "Renamed")


def test_a_stale_base_updated_at_is_rejected(world: World) -> None:
    chapter = world.chapters.create_chapter(OWNER, world.novel_id)
    loaded = world.drafts.get_draft(OWNER, world.novel_id, chapter.chapter_id).chapter.updated_at
    world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("Tab A", base_updated_at=loaded))

    with pytest.raises(ConflictError):
        world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("Tab B", base_updated_at=loaded))
    assert world.drafts.get_draft(OWNER, world.novel_id, chapter.chapter_id).body == "Tab A"


def test_publish_validates_title_and_body_and_publishes_the_novel_once(world: World) -> None:
    chapter = world.chapters.create_chapter(OWNER, world.novel_id, "Opening")
    with pytest.raises(ValidationError) as empty_body:
        world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)
    world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("   "))
    with pytest.raises(ValidationError) as blank_body:
        world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)
    world.chapter_repo.save(replace(world.chapter_repo.get(world.novel_id, chapter.chapter_id), title=" "))
    world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("Body"))
    with pytest.raises(ValidationError) as blank_title:
        world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)
    assert (empty_body.value.field, blank_body.value.field, blank_title.value.field) == ("body", "body", "title")

    world.chapters.rename_chapter(OWNER, world.novel_id, chapter.chapter_id, "Opening")
    published = world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)
    novel = world.novel_repo.get(world.novel_id)
    again = world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)

    assert published.status is ChapterStatus.PUBLISHED
    assert published.published_at == published.last_published_at == novel.updated_at
    assert novel.status is NovelStatus.PUBLISHED
    # Nothing pending: publishing again changes nothing.
    assert again == published
    assert world.novel_repo.get(world.novel_id).updated_at == novel.updated_at


def test_unpublish_hides_the_chapter_and_keeps_its_content(world: World) -> None:
    chapter = world.chapters.create_chapter(OWNER, world.novel_id, "Opening", "Text")
    first = world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)

    hidden = world.chapters.unpublish_chapter(OWNER, world.novel_id, chapter.chapter_id)

    assert (hidden.status, hidden.visible_published_version, hidden.has_unpublished_changes) == (ChapterStatus.DRAFT, None, False)
    assert hidden.published_at == first.published_at
    with pytest.raises(NotFoundError):
        world.drafts.get_published(READER, world.novel_id, chapter.chapter_id)
    with pytest.raises(NotFoundError):
        world.chapters.list_chapters(READER, world.novel_id)
    with pytest.raises(NotFoundError):
        world.novels.get_novel(READER, world.novel_id)
    assert world.drafts.get_draft(OWNER, world.novel_id, chapter.chapter_id).body == "Text"
    assert world.chapters.unpublish_chapter(OWNER, world.novel_id, chapter.chapter_id) == hidden
    # The previously published version stays immutable after unpublishing.
    edited = world.drafts.save_draft(OWNER, world.novel_id, chapter.chapter_id, SaveDraftCommand("Rewritten"))
    assert edited.chapter.latest_version == 2
    assert world.content.get_version(world.novel_id, chapter.chapter_id, 1).body == "Text"


def test_rename_changes_the_title_readers_see_immediately(world: World) -> None:
    chapter = world.chapters.create_chapter(OWNER, world.novel_id, "Opening", "Text")
    world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)

    renamed = world.chapters.rename_chapter(OWNER, world.novel_id, chapter.chapter_id, "Prologue")

    assert renamed.title == "Prologue"
    assert not renamed.has_unpublished_changes
    assert world.drafts.get_published(READER, world.novel_id, chapter.chapter_id).chapter.title == "Prologue"
    with pytest.raises(NotFoundError):
        world.chapters.rename_chapter(OTHER_EDITOR, world.novel_id, chapter.chapter_id, "Mine")


def test_delete_chapter_removes_content_and_compacts_display_order(world: World) -> None:
    first, second, third = (world.chapters.create_chapter(OWNER, world.novel_id, title, "Body") for title in ("A", "B", "C"))

    world.chapters.delete_chapter(OWNER, world.novel_id, second.chapter_id)

    remaining = world.chapters.list_manuscript_chapters(OWNER, world.novel_id)
    assert [(item.chapter_id, item.display_order) for item in remaining] == [(first.chapter_id, 1), (third.chapter_id, 2)]
    assert world.content.get_latest(world.novel_id, second.chapter_id) is None
    with pytest.raises(NotFoundError):
        world.chapters.delete_chapter(OWNER, world.novel_id, second.chapter_id)
    with pytest.raises(NotFoundError):
        world.chapters.delete_chapter(OTHER_EDITOR, world.novel_id, first.chapter_id)
    assert world.chapters.create_chapter(OWNER, world.novel_id).display_order == 3


def test_reorder_requires_an_exact_permutation(world: World) -> None:
    first, second, third = (world.chapters.create_chapter(OWNER, world.novel_id, title) for title in ("A", "B", "C"))
    ids = [first.chapter_id, second.chapter_id, third.chapter_id]

    for invalid in ([ids[0], ids[1]], [*ids, "unknown"], [ids[0], ids[0], ids[1]], [ids[0], ids[1], "unknown"]):
        with pytest.raises(ValidationError) as error:
            world.chapters.reorder_chapters(OWNER, world.novel_id, invalid)
        assert error.value.field == "chapterIds"

    reordered = world.chapters.reorder_chapters(OWNER, world.novel_id, [ids[2], ids[0], ids[1]])

    assert [(item.chapter_id, item.display_order) for item in reordered] == [(ids[2], 1), (ids[0], 2), (ids[1], 3)]
    with pytest.raises(NotFoundError):
        world.chapters.reorder_chapters(OTHER_EDITOR, world.novel_id, ids)
    with pytest.raises(ForbiddenError):
        world.chapters.reorder_chapters(READER, world.novel_id, ids)


def test_delete_manuscript_removes_chapters_content_and_favorites(world: World) -> None:
    chapter = world.chapters.create_chapter(OWNER, world.novel_id, "Opening", "Text")
    world.chapters.publish_chapter(OWNER, world.novel_id, chapter.chapter_id)
    world.novels.add_favorite(READER, world.novel_id)
    keep = world.novels.create_novel(OWNER, CreateNovelCommand("Keep", OWNER.user_id)).novel.id
    world.library.save(LibraryEntry(READER.user_id, keep, "2026-12-20"))

    with pytest.raises(NotFoundError):
        world.novels.delete_manuscript(OTHER_EDITOR, world.novel_id)
    with pytest.raises(ForbiddenError):
        world.novels.delete_manuscript(READER, world.novel_id)

    world.novels.delete_manuscript(OWNER, world.novel_id)

    assert world.novel_repo.get(world.novel_id) is None
    assert world.chapter_repo.list_by_novel(world.novel_id) == []
    assert world.content.get_latest(world.novel_id, chapter.chapter_id) is None
    assert [entry.novel_id for entry in world.library.list_by_user(READER.user_id)] == [keep]
    with pytest.raises(NotFoundError):
        world.novels.delete_manuscript(OWNER, world.novel_id)


def _legacy_published_chapter(world: World) -> ChapterId:
    """A published chapter from before version tracking, with two stored versions."""
    legacy = ChapterId("legacy")
    world.chapter_repo.save(Chapter(world.novel_id, legacy, "Old", 1, ChapterStatus.PUBLISHED, published_at="2026-01-01"))
    for version in (1, 2):
        world.content.save(ChapterContent(world.novel_id, legacy, version, f"Old text v{version}", "2026-01-01", OWNER.user_id))
    world.novel_repo.save(world.novel_repo.get(world.novel_id).publish("2026-01-01"))
    return legacy


class CountingChapters(InMemoryChapterRepository):
    """Counts every write so read paths can be shown to write nothing."""

    def __init__(self) -> None:
        super().__init__()
        self.writes = 0

    def save(self, chapter: Chapter) -> Chapter:
        self.writes += 1
        return super().save(chapter)

    def initialize_versions(self, *args: object) -> bool:
        self.writes += 1
        return super().initialize_versions(*args)  # type: ignore[arg-type]


def test_reads_of_a_legacy_chapter_derive_versions_without_writing(world: World) -> None:
    counting = CountingChapters()
    world.chapter_repo = counting
    world.chapters = ChapterMetadataUseCases(world.novel_repo, counting, SequentialIds(), world.content, TickingClock())
    world.drafts = ChapterContentUseCases(world.novel_repo, world.content, TickingClock(), counting)
    legacy = _legacy_published_chapter(world)
    counting.writes = 0

    reader_view = world.drafts.get_published(READER, world.novel_id, legacy)
    draft = world.drafts.get_draft(OWNER, world.novel_id, legacy)
    listed = world.chapters.list_manuscript_chapters(OWNER, world.novel_id)

    assert (reader_view.content.version, reader_view.content.body) == (2, "Old text v2")
    assert (draft.body, draft.chapter.latest_version, draft.chapter.published_version, draft.chapter.word_count) == ("Old text v2", 2, 2, 3)
    assert not listed[0].has_unpublished_changes
    assert counting.writes == 0
    assert counting.get(world.novel_id, legacy).needs_reconciliation


def test_a_first_reader_access_racing_a_draft_save_keeps_the_published_text(world: World) -> None:
    legacy = _legacy_published_chapter(world)
    real_get_latest = world.content.get_latest
    fired = False

    def get_latest_with_concurrent_save(novel_id: NovelId, chapter_id: ChapterId) -> ChapterContent | None:
        # The author's first autosave lands while the reader is deriving versions.
        nonlocal fired
        if not fired:
            fired = True
            real_result = real_get_latest(novel_id, chapter_id)
            world.drafts.save_draft(OWNER, world.novel_id, legacy, SaveDraftCommand("SECRET UNPUBLISHED EDIT"))
            assert real_result is not None and real_result.version == 2
            return real_get_latest(novel_id, chapter_id)
        return real_get_latest(novel_id, chapter_id)

    world.content.get_latest = get_latest_with_concurrent_save  # type: ignore[method-assign]

    reader_view = world.drafts.get_published(READER, world.novel_id, legacy)

    assert fired
    assert (reader_view.content.version, reader_view.content.body) == (2, "Old text v2")
    stored = world.chapter_repo.get(world.novel_id, legacy)
    assert (stored.latest_version, stored.published_version, stored.has_unpublished_changes) == (3, 2, True)
    assert world.drafts.get_published(READER, world.novel_id, legacy).content.body == "Old text v2"


def test_writes_persist_legacy_versions_once_and_backfill_is_idempotent(world: World) -> None:
    legacy = _legacy_published_chapter(world)
    world.chapter_repo.save(Chapter(world.novel_id, ChapterId("legacy-draft"), "Draft", 2))
    world.content.save(ChapterContent(world.novel_id, ChapterId("legacy-draft"), 1, "Draft words here", "2026-01-01", OWNER.user_id))

    saved = world.drafts.save_draft(OWNER, world.novel_id, legacy, SaveDraftCommand("New"))

    assert (saved.chapter.latest_version, saved.chapter.published_version) == (3, 2)
    assert backfill_chapter_versions(world.chapter_repo, world.content) == 1
    assert backfill_chapter_versions(world.chapter_repo, world.content) == 0
    draft = world.chapter_repo.get(world.novel_id, ChapterId("legacy-draft"))
    assert (draft.latest_version, draft.published_version, draft.word_count, draft.title) == (1, None, 3, "Draft")
    # A conditional update never overwrites a reconciled chapter.
    assert not world.chapter_repo.initialize_versions(world.novel_id, legacy, 9, 9, 9)
    assert world.chapter_repo.get(world.novel_id, legacy).latest_version == 3


@pytest.mark.parametrize(
    ("body", "words"),
    [
        ("", 0),
        ("  \n\t ", 0),
        ("The quick brown fox", 4),
        ("我爱你", 3),
        ("これはペンです", 7),
        ("ｶﾀｶﾅ", 4),
        ("안녕하세요 세계", 7),
        ("ආයුබෝවන් ලෝකය", 2),
        ("Chapter 1: 世界 begins", 5),
        ("𠀀𠀁", 2),
    ],
)
def test_word_count_counts_cjk_characters_and_whitespace_separated_words(body: str, words: int) -> None:
    assert count_words(body) == words
