"""Reader catalog query semantics shared by every repository implementation.

The SQL repository translates these rules into a single query; the in-memory
implementation applies :func:`matches_catalog_query` and
:func:`sort_catalog` directly, so both return the same page for the same data.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from albedo_novels_core.domain.models import CompletionStatus, ModerationState, NovelStatus, NovelSummary


class CatalogSort(StrEnum):
    POPULAR = "popular"
    UPDATED = "updated"
    NEW = "new"
    TITLE = "title"


DEFAULT_CATALOG_SORT = CatalogSort.UPDATED
MAX_CATALOG_QUERY_LENGTH = 100


@dataclass(frozen=True)
class CatalogQuery:
    """Filters, order, and page of the public novel catalog.

    ``text`` matches case-insensitively as a substring of the title, the
    author name, or any tag. ``genre`` is a genre slug and ``completion_status``
    the novel's completion status.
    """

    text: str | None = None
    genre: str | None = None
    completion_status: CompletionStatus | None = None
    sort: CatalogSort = DEFAULT_CATALOG_SORT
    limit: int = 20
    offset: int = 0


@dataclass(frozen=True)
class CatalogPage:
    items: Sequence[NovelSummary]
    total: int


def matches_catalog_query(summary: NovelSummary, query: CatalogQuery) -> bool:
    novel = summary.novel
    if not summary.is_publicly_visible:
        return False
    if query.genre is not None and query.genre not in novel.genres:
        return False
    if query.completion_status is not None and novel.completion_status != query.completion_status:
        return False
    if query.text:
        needle = query.text.lower()
        haystacks = (novel.title.lower(), novel.display_author_name.lower(), *novel.tags)
        if not any(needle in haystack for haystack in haystacks):
            return False
    return True


# Each order is a list of (key, descending) pairs, most significant first, and
# always ends with the novel ID so ties are deterministic. Missing timestamps
# sort as the empty string, i.e. last in descending order.
_SORT_KEYS: dict[CatalogSort, list[tuple[Callable[[NovelSummary], Any], bool]]] = {
    CatalogSort.POPULAR: [
        (lambda item: item.stats.favorite_count, True),
        (lambda item: item.stats.latest_chapter_published_at or "", True),
        (lambda item: item.novel.id, False),
    ],
    CatalogSort.UPDATED: [
        (lambda item: item.stats.latest_chapter_published_at or "", True),
        (lambda item: item.novel.id, False),
    ],
    CatalogSort.NEW: [
        (lambda item: item.stats.first_chapter_published_at or "", True),
        (lambda item: item.novel.created_at, True),
        (lambda item: item.novel.id, False),
    ],
    CatalogSort.TITLE: [
        (lambda item: item.novel.title.lower(), False),
        (lambda item: item.novel.id, False),
    ],
}


def sort_catalog(items: Sequence[NovelSummary], sort: CatalogSort) -> list[NovelSummary]:
    ordered = list(items)
    for key, descending in reversed(_SORT_KEYS[sort]):
        ordered.sort(key=key, reverse=descending)
    return ordered


@dataclass(frozen=True)
class ModerationQuery:
    """Filters and page of the administrators' novel list.

    The list holds every novel that has ever been published (status
    ``published``, whether taken down or not); draft-only novels never appear.
    ``text`` matches case-insensitively as a substring of the title or author
    name, or exactly as the novel ID or author ID. ``state`` is the
    moderation state. Items are ordered by ``updatedAt`` (newest first), then ID.
    """

    text: str | None = None
    state: ModerationState | None = None
    limit: int = 20
    offset: int = 0


def matches_moderation_query(summary: NovelSummary, query: ModerationQuery) -> bool:
    novel = summary.novel
    if novel.status != NovelStatus.PUBLISHED:
        return False
    if query.state is not None and novel.moderation.state != query.state:
        return False
    if query.text:
        needle = query.text.lower()
        if not (
            needle in novel.title.lower()
            or needle in novel.display_author_name.lower()
            or query.text in (novel.id, novel.author_id)
        ):
            return False
    return True


def sort_moderation(items: Sequence[NovelSummary]) -> list[NovelSummary]:
    by_id = sorted(items, key=lambda item: item.novel.id)
    return sorted(by_id, key=lambda item: item.novel.updated_at, reverse=True)
