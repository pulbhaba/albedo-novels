"""In-memory seeded novel DAO used for local development and tests."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable

from albedo_novels_core.domain.models import (
    Chapter,
    ChapterContent,
    ChapterId,
    ChapterStatus,
    CoverImage,
    Moderation,
    Novel,
    NovelId,
    NovelStatus,
    UserId,
    count_words,
    normalize_isbn,
)
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryContentStorage,
    ensure_unique_isbn,
    keep_stored_moderation,
)


@dataclass(frozen=True)
class SeededNovel:
    id: str
    title: str
    author_id: str
    status: NovelStatus
    created_at: str
    updated_at: str
    isbn: str | None = None


DEFAULT_SEED: tuple[SeededNovel, ...] = (
    SeededNovel("novel-001", "The Glass Compass", "user-1", NovelStatus.PUBLISHED, "2026-01-04T09:30:00+00:00", "2026-01-12T12:15:00+00:00", "978-000000001"),
    SeededNovel("novel-002", "A Map for Forgetting", "user-2", NovelStatus.PUBLISHED, "2026-02-18T18:05:00+00:00", "2026-02-22T08:42:00+00:00", "978-000000002"),
    SeededNovel("novel-003", "Saltwater Letters", "user-3", NovelStatus.PUBLISHED, "2026-03-01T07:00:00+00:00", "2026-03-01T07:00:00+00:00", "978-000000003"),
    SeededNovel("novel-004", "Draft: Iron Orchids", "user-1", NovelStatus.DRAFT, "2026-04-09T15:20:00+00:00", "2026-08-01T10:00:00+00:00"),
)


def _materialise(seed: SeededNovel) -> Novel:
    return Novel(
        id=NovelId(seed.id),
        title=seed.title,
        author_id=UserId(seed.author_id),
        status=seed.status,
        created_at=seed.created_at,
        updated_at=seed.updated_at,
        isbn=normalize_isbn(seed.isbn),
        last_modified_user_id=UserId(seed.author_id),
    )


class SeededNovelDao:
    def __init__(self, seeds: Iterable[SeededNovel] | None = None) -> None:
        self._novels = _ordered([_materialise(seed) for seed in (seeds if seeds is not None else DEFAULT_SEED)])

    def save(self, novel: Novel) -> Novel:
        ensure_unique_isbn(novel, self._novels)
        novel = keep_stored_moderation(novel, self.get(novel.id))
        self._novels = _ordered([existing for existing in self._novels if existing.id != novel.id] + [novel])
        return novel

    def set_moderation(self, novel_id: NovelId, moderation: Moderation) -> bool:
        novel = self.get(novel_id)
        if novel is None:
            return False
        self._novels = [replace(item, moderation=moderation) if item.id == novel_id else item for item in self._novels]
        return True

    def set_cover_image(self, novel_id: NovelId, cover: CoverImage | None) -> bool:
        if self.get(novel_id) is None:
            return False
        self._novels = [replace(item, cover_image=cover) if item.id == novel_id else item for item in self._novels]
        return True

    def rename_author(self, author_id: UserId, author_name: str) -> int:
        stale = {
            novel.id for novel in self._novels
            if novel.author_id == author_id and novel.author_name != author_name
        }
        self._novels = [replace(item, author_name=author_name) if item.id in stale else item for item in self._novels]
        return len(stale)

    def get(self, novel_id: NovelId, for_update: bool = False) -> Novel | None:
        return next((novel for novel in self._novels if novel.id == novel_id), None)

    def list_published(self) -> list[Novel]:
        return [novel for novel in self._novels if novel.status == NovelStatus.PUBLISHED]

    def list_by_author(self, author_id: UserId) -> list[Novel]:
        return [novel for novel in self._novels if novel.author_id == author_id]

    def list_all(self, limit: int, offset: int) -> list[Novel]:
        return self._novels[offset : offset + limit]

    def count_all(self) -> int:
        return len(self._novels)

    def delete(self, novel_id: NovelId) -> None:
        self._novels = [novel for novel in self._novels if novel.id != novel_id]


def _ordered(novels: Iterable[Novel]) -> list[Novel]:
    by_id = sorted(novels, key=lambda novel: novel.id)
    return sorted(by_id, key=lambda novel: novel.created_at, reverse=True)


dao_test = SeededNovelDao


def seeded_chapter_id(novel_id: str) -> ChapterId:
    """Return the unique ID of the first seeded chapter of a seeded novel."""
    return ChapterId(f"{novel_id}-chapter-1")


def _seed_body(seed: SeededNovel) -> str:
    return f"The opening chapter of {seed.title}."


def seeded_chapters() -> InMemoryChapterRepository:
    """One published opening chapter for every published seeded novel."""
    return InMemoryChapterRepository(
        Chapter(
            NovelId(seed.id),
            seeded_chapter_id(seed.id),
            "Chapter 1",
            1,
            ChapterStatus.PUBLISHED,
            published_at=seed.updated_at,
            created_at=seed.updated_at,
            updated_at=seed.updated_at,
            last_published_at=seed.updated_at,
            word_count=count_words(_seed_body(seed)),
            published_version=1,
            latest_version=1,
            published_word_count=count_words(_seed_body(seed)),
        )
        for seed in DEFAULT_SEED
        if seed.status == NovelStatus.PUBLISHED
    )


def seeded_content() -> InMemoryContentStorage:
    """Content for every seeded published chapter so seeded reads succeed."""
    storage = InMemoryContentStorage()
    for seed in DEFAULT_SEED:
        if seed.status != NovelStatus.PUBLISHED:
            continue
        storage.save(ChapterContent(
            novel_id=NovelId(seed.id),
            chapter_id=seeded_chapter_id(seed.id),
            version=1,
            body=_seed_body(seed),
            created_at=seed.updated_at,
            created_by=UserId(seed.author_id),
        ))
    return storage
