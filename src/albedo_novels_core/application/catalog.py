"""Read-side implementations built only from the write-side ports.

These are the reference semantics for summaries and the catalog. They suit
in-memory repositories; SQL deployments use an aggregate-query implementation
of the same :class:`NovelQueries` port.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence

from albedo_novels_core.application.ports import (
    ChapterRepository,
    LibraryRepository,
    NovelRepository,
    ReadingProgressRepository,
)
from albedo_novels_core.domain.catalog import CatalogPage, CatalogQuery, matches_catalog_query, sort_catalog
from albedo_novels_core.domain.models import (
    Chapter,
    Genre,
    LatestChapter,
    Novel,
    NovelId,
    NovelStats,
    NovelSummary,
    ReadingProgress,
    ReadingProgressView,
    ReadingState,
    UserId,
    published_in_reading_order,
)


class PortBackedNovelQueries:
    def __init__(
        self,
        novels: NovelRepository,
        chapters: ChapterRepository | None,
        library: LibraryRepository,
    ) -> None:
        self._novels = novels
        self._chapters = chapters
        self._library = library

    def summaries(self, novel_ids: Sequence[NovelId]) -> dict[NovelId, NovelSummary]:
        found: dict[NovelId, NovelSummary] = {}
        for novel_id in dict.fromkeys(novel_ids):
            novel = self._novels.get(novel_id)
            if novel is not None:
                found[novel.id] = self._summary(novel)
        return found

    def search_catalog(self, query: CatalogQuery) -> CatalogPage:
        candidates = (self._summary(novel) for novel in self._novels.list_published())
        matching = sort_catalog([item for item in candidates if matches_catalog_query(item, query)], query.sort)
        return CatalogPage(items=matching[query.offset : query.offset + query.limit], total=len(matching))

    def _summary(self, novel: Novel) -> NovelSummary:
        chapters = self._chapters.list_by_novel(novel.id) if self._chapters is not None else []
        published_times = [chapter.published_at for chapter in chapters if chapter.is_published and chapter.published_at]
        published = sum(1 for chapter in chapters if chapter.is_published)
        return NovelSummary(
            novel=novel,
            stats=NovelStats(
                published_chapter_count=published,
                draft_chapter_count=len(chapters) - published,
                latest_chapter_published_at=max(published_times, default=None),
                first_chapter_published_at=min(published_times, default=None),
                favorite_count=self._library.count_by_novel(novel.id),
            ),
        )


class PortBackedReadingQueries:
    """Reading states from the chapter and progress ports, one novel at a time.

    The reference semantics for :class:`ReadingQueries`; SQL deployments use
    aggregate queries instead.
    """

    def __init__(self, chapters: ChapterRepository | None, progress: ReadingProgressRepository | None) -> None:
        self._chapters = chapters
        self._progress = progress

    def reading_states(self, user_id: UserId, novel_ids: Sequence[NovelId]) -> dict[NovelId, ReadingState]:
        states: dict[NovelId, ReadingState] = {}
        for novel_id in dict.fromkeys(novel_ids):
            chapters = self._chapters.list_by_novel(novel_id) if self._chapters is not None else []
            stored = self._progress.get(user_id, novel_id) if self._progress is not None else None
            states[novel_id] = reading_state(published_in_reading_order(chapters), stored)
        return states


def reading_state(published: Sequence[Chapter], stored: ReadingProgress | None) -> ReadingState:
    """Place stored progress among a novel's published chapters in reading order."""
    latest = None
    if published:
        last = published[-1]
        latest = LatestChapter(last.chapter_id, len(published), last.title, last.published_at)
    view = None
    if stored is not None:
        number = next(
            (index for index, chapter in enumerate(published, start=1) if chapter.chapter_id == stored.chapter_id),
            None,
        )
        if number is not None:
            view = ReadingProgressView(stored, number)
    return ReadingState(published_chapter_count=len(published), latest_chapter=latest, progress=view)


class StaticGenreRepository:
    """A fixed, in-memory genre list."""

    def __init__(self, genres: Iterable[Genre]) -> None:
        self._genres = list(genres)

    def list_genres(self) -> list[Genre]:
        return list(self._genres)
