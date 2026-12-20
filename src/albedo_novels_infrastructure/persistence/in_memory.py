"""In-memory persistence adapters for framework-free tests."""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace

from albedo_novels_core.application.use_cases import DuplicateIsbnError
from albedo_novels_core.domain.metadata import ValidationError
from albedo_novels_core.domain.models import (
    ChapterContent,
    ChapterContentMetadata,
    Chapter,
    ChapterId,
    CoverImage,
    LibraryEntry,
    Moderation,
    Novel,
    NovelId,
    NovelStatus,
    ReadingProgress,
    UserId,
    normalize_isbn,
)


class InMemoryCoverImageStorage:
    """Store cover images in memory, keyed by novel and file name."""

    def __init__(self) -> None:
        self._objects: dict[tuple[NovelId, str], bytes] = {}

    def put(self, novel_id: NovelId, cover: CoverImage, data: bytes) -> None:
        self._objects[(novel_id, cover.file_name)] = bytes(data)

    def get(self, novel_id: NovelId, cover: CoverImage) -> bytes | None:
        return self._objects.get((novel_id, cover.file_name))

    def delete(self, novel_id: NovelId, cover: CoverImage) -> None:
        self._objects.pop((novel_id, cover.file_name), None)

    def delete_novel(self, novel_id: NovelId) -> None:
        for key in [key for key in self._objects if key[0] == novel_id]:
            del self._objects[key]

    def file_names(self, novel_id: NovelId) -> list[str]:
        return sorted(name for owner, name in self._objects if owner == novel_id)


class InMemoryContentStorage:
    """Store chapter versions independently from novel metadata."""

    def __init__(self) -> None:
        self._content: dict[tuple[NovelId, ChapterId, int], ChapterContent] = {}

    def save(self, content: ChapterContent) -> ChapterContent:
        self._content[(content.novel_id, content.chapter_id, content.version)] = content
        return content

    def get_latest(self, novel_id: NovelId, chapter_id: ChapterId) -> ChapterContent | None:
        versions = [item for item in self._content.values() if item.novel_id == novel_id and item.chapter_id == chapter_id]
        return max(versions, key=lambda item: item.version, default=None)

    def get_version(self, novel_id: NovelId, chapter_id: ChapterId, version: int) -> ChapterContent | None:
        return self._content.get((novel_id, chapter_id, version))

    def list_versions(self, novel_id: NovelId, chapter_id: ChapterId) -> list[ChapterContentMetadata]:
        versions = [item for item in self._content.values() if item.novel_id == novel_id and item.chapter_id == chapter_id]
        return [item.metadata() for item in sorted(versions, key=lambda item: item.version, reverse=True)]

    def delete_chapter(self, novel_id: NovelId, chapter_id: ChapterId) -> None:
        for key in [key for key in self._content if key[0] == novel_id and key[1] == chapter_id]:
            del self._content[key]

    def delete_novel(self, novel_id: NovelId) -> None:
        for key in [key for key in self._content if key[0] == novel_id]:
            del self._content[key]


class InMemoryChapterRepository:
    """Store chapter navigation metadata independently from chapter bodies.

    Chapters are keyed by chapter ID alone, matching the SQL primary key, so a
    chapter ID identifies exactly one chapter across all novels.
    """

    def __init__(self, chapters: Iterable[Chapter] = ()) -> None:
        self._chapters: dict[ChapterId, Chapter] = {}
        for chapter in chapters:
            self.save(chapter)

    def save(self, chapter: Chapter) -> Chapter:
        self._chapters[chapter.chapter_id] = chapter
        return chapter

    def create(self, chapter: Chapter) -> Chapter:
        last = max((item.display_order for item in self.list_by_novel(chapter.novel_id)), default=0)
        return self.save(replace(chapter, display_order=last + 1))

    def get(self, novel_id: NovelId, chapter_id: ChapterId, for_update: bool = False) -> Chapter | None:
        chapter = self._chapters.get(chapter_id)
        return chapter if chapter is not None and chapter.novel_id == novel_id else None

    def list_by_novel(self, novel_id: NovelId) -> list[Chapter]:
        chapters = (chapter for chapter in self._chapters.values() if chapter.novel_id == novel_id)
        return sorted(chapters, key=lambda chapter: (chapter.display_order, chapter.chapter_id))

    def delete(self, novel_id: NovelId, chapter_id: ChapterId) -> None:
        if self.get(novel_id, chapter_id) is None:
            return
        del self._chapters[chapter_id]
        self._renumber([chapter.chapter_id for chapter in self.list_by_novel(novel_id)])

    def reorder(self, novel_id: NovelId, chapter_ids: Sequence[ChapterId]) -> None:
        current = {chapter.chapter_id for chapter in self.list_by_novel(novel_id)}
        if len(chapter_ids) != len(current) or set(chapter_ids) != current:
            raise ValidationError("chapterIds", "chapterIds must list every chapter of the novel exactly once.")
        self._renumber(chapter_ids)

    def delete_by_novel(self, novel_id: NovelId) -> None:
        for chapter in self.list_by_novel(novel_id):
            del self._chapters[chapter.chapter_id]

    def initialize_versions(
        self,
        novel_id: NovelId,
        chapter_id: ChapterId,
        latest_version: int,
        published_version: int | None,
        word_count: int,
    ) -> bool:
        chapter = self.get(novel_id, chapter_id)
        if chapter is None or chapter.latest_version is not None:
            return False
        self._chapters[chapter_id] = replace(
            chapter, latest_version=latest_version, published_version=published_version, word_count=word_count
        )
        return True

    def list_unreconciled(self, limit: int) -> list[Chapter]:
        pending = [chapter for chapter in self._chapters.values() if chapter.latest_version is None]
        return sorted(pending, key=lambda chapter: chapter.chapter_id)[:limit]

    def initialize_published_word_count(self, novel_id: NovelId, chapter_id: ChapterId, word_count: int) -> bool:
        chapter = self.get(novel_id, chapter_id)
        if chapter is None or not chapter.is_published or chapter.published_word_count is not None:
            return False
        self._chapters[chapter_id] = replace(chapter, published_word_count=word_count)
        return True

    def list_missing_published_word_count(self, limit: int) -> list[Chapter]:
        pending = [
            chapter for chapter in self._chapters.values()
            if chapter.is_published and chapter.published_word_count is None
        ]
        return sorted(pending, key=lambda chapter: chapter.chapter_id)[:limit]

    def _renumber(self, chapter_ids: Sequence[ChapterId]) -> None:
        for position, chapter_id in enumerate(chapter_ids, start=1):
            self._chapters[chapter_id] = replace(self._chapters[chapter_id], display_order=position)


class InMemoryNovelRepository:
    """Store novel metadata in an isolated, deterministic in-memory store."""

    def __init__(self, novels: Iterable[Novel] = ()) -> None:
        self._novels: dict[NovelId, Novel] = {}
        for novel in novels:
            self.save(novel)

    def save(self, novel: Novel) -> Novel:
        ensure_unique_isbn(novel, self._novels.values())
        novel = keep_stored_moderation(novel, self._novels.get(novel.id))
        self._novels[novel.id] = novel
        return novel

    def set_moderation(self, novel_id: NovelId, moderation: Moderation) -> bool:
        novel = self._novels.get(novel_id)
        if novel is None:
            return False
        self._novels[novel_id] = replace(novel, moderation=moderation)
        return True

    def set_cover_image(self, novel_id: NovelId, cover: CoverImage | None) -> bool:
        novel = self._novels.get(novel_id)
        if novel is None:
            return False
        self._novels[novel_id] = replace(novel, cover_image=cover)
        return True

    def rename_author(self, author_id: UserId, author_name: str) -> int:
        stale = [
            novel for novel in self._novels.values()
            if novel.author_id == author_id and novel.author_name != author_name
        ]
        for novel in stale:
            self._novels[novel.id] = replace(novel, author_name=author_name)
        return len(stale)

    def get(self, novel_id: NovelId, for_update: bool = False) -> Novel | None:
        return self._novels.get(novel_id)

    def list_published(self) -> list[Novel]:
        return self._ordered(
            novel for novel in self._novels.values() if novel.status == NovelStatus.PUBLISHED
        )

    def list_by_author(self, author_id: UserId) -> list[Novel]:
        return self._ordered(novel for novel in self._novels.values() if novel.author_id == author_id)

    def list_all(self, limit: int, offset: int) -> list[Novel]:
        return self._ordered(self._novels.values())[offset : offset + limit]

    def count_all(self) -> int:
        return len(self._novels)

    def delete(self, novel_id: NovelId) -> None:
        self._novels.pop(novel_id, None)

    @staticmethod
    def _ordered(novels: Iterable[Novel]) -> list[Novel]:
        by_id = sorted(novels, key=lambda novel: novel.id)
        return sorted(by_id, key=lambda novel: novel.created_at, reverse=True)


def keep_stored_moderation(novel: Novel, stored: Novel | None) -> Novel:
    """Mirror the SQL repository: ``save`` never changes an existing novel's moderation or cover image."""
    if stored is None or (stored.moderation, stored.cover_image) == (novel.moderation, novel.cover_image):
        return novel
    return replace(novel, moderation=stored.moderation, cover_image=stored.cover_image)


def ensure_unique_isbn(novel: Novel, existing: Iterable[Novel]) -> None:
    """Mirror the SQL unique ISBN constraint; novels without an ISBN never collide."""
    isbn = normalize_isbn(novel.isbn)
    if isbn is None:
        return
    if any(other.id != novel.id and normalize_isbn(other.isbn) == isbn for other in existing):
        raise DuplicateIsbnError(novel.isbn)


class InMemoryLibraryRepository:
    """Store favorites in an isolated, in-memory repository."""

    def __init__(self, entries: Iterable[LibraryEntry] = ()) -> None:
        self._entries = {(entry.user_id, entry.novel_id): entry for entry in entries}

    def save(self, entry: LibraryEntry) -> LibraryEntry:
        key = (entry.user_id, entry.novel_id)
        if key not in self._entries:
            self._entries[key] = entry
        return self._entries[key]

    def delete(self, user_id: UserId, novel_id: NovelId) -> None:
        self._entries.pop((user_id, novel_id), None)

    def list_by_user(self, user_id: UserId) -> list[LibraryEntry]:
        entries = [entry for entry in self._entries.values() if entry.user_id == user_id]
        by_novel_id = sorted(entries, key=lambda entry: entry.novel_id)
        return sorted(by_novel_id, key=lambda entry: entry.created_at, reverse=True)

    def count_by_novel(self, novel_id: NovelId) -> int:
        return sum(1 for entry in self._entries.values() if entry.novel_id == novel_id)

    def delete_by_novel(self, novel_id: NovelId) -> None:
        for key in [key for key in self._entries if key[1] == novel_id]:
            del self._entries[key]

    def contains(self, user_id: UserId, novel_id: NovelId) -> bool:
        return (user_id, novel_id) in self._entries


class InMemoryReadingProgressRepository:
    """Store one reading position per user and novel."""

    def __init__(self, entries: Iterable[ReadingProgress] = ()) -> None:
        self._entries = {(entry.user_id, entry.novel_id): entry for entry in entries}

    def save(self, progress: ReadingProgress) -> ReadingProgress:
        self._entries[(progress.user_id, progress.novel_id)] = progress
        return progress

    def get(self, user_id: UserId, novel_id: NovelId) -> ReadingProgress | None:
        return self._entries.get((user_id, novel_id))

    def delete_by_novel(self, novel_id: NovelId) -> None:
        for key in [key for key in self._entries if key[1] == novel_id]:
            del self._entries[key]

    def delete_by_chapter(self, novel_id: NovelId, chapter_id: ChapterId) -> None:
        for key, entry in list(self._entries.items()):
            if entry.novel_id == novel_id and entry.chapter_id == chapter_id:
                del self._entries[key]
