"""Read-side implementations built only from the write-side ports.

These are the reference semantics for summaries and the catalog. They suit
in-memory repositories; SQL deployments use an aggregate-query implementation
of the same :class:`NovelQueries` port.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence

from albedo_novels_core.application.ports import ChapterRepository, LibraryRepository, NovelRepository
from albedo_novels_core.domain.catalog import CatalogPage, CatalogQuery, matches_catalog_query, sort_catalog
from albedo_novels_core.domain.models import Genre, Novel, NovelId, NovelStats, NovelSummary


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


class StaticGenreRepository:
    """A fixed, in-memory genre list."""

    def __init__(self, genres: Iterable[Genre]) -> None:
        self._genres = list(genres)

    def list_genres(self) -> list[Genre]:
        return list(self._genres)
