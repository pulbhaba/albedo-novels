"""One catalog data set and its expected results, shared by every backend test.

The in-memory use cases, the SQLite repository, the FastAPI adapter, and the
Lambda adapter all run the same cases so their catalog semantics stay equal.
"""
from __future__ import annotations

from typing import Any

from albedo_novels_core.application import ListNovelsQuery
from albedo_novels_core.domain.catalog import CatalogSort
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterId,
    ChapterStatus,
    CompletionStatus,
    LibraryEntry,
    Novel,
    NovelId,
    NovelStatus,
    UserId,
)


def _time(day: str) -> str:
    return f"2026-{day}T00:00:00+00:00"


def _novel(
    novel_id: str,
    title: str,
    created: str,
    *,
    author_name: str | None,
    genres: tuple[str, ...] = (),
    tags: tuple[str, ...] = (),
    completion: CompletionStatus = CompletionStatus.ONGOING,
    status: NovelStatus = NovelStatus.PUBLISHED,
) -> Novel:
    return Novel(
        id=NovelId(novel_id),
        title=title,
        author_id=UserId(f"{novel_id}-writer"),
        status=status,
        created_at=_time(created),
        updated_at=_time(created),
        synopsis=f"About {title}.",
        genres=genres,
        tags=tags,
        completion_status=completion,
        author_name=author_name,
    )


def catalog_novels() -> list[Novel]:
    return [
        _novel("n-dragon", "Dragon Ledger", "01-01", author_name="Ash Vale",
               genres=("fantasy", "adventure"), tags=("dragons", "slow burn")),
        _novel("n-star", "Starfall Academy", "02-01", author_name="Mira Quell",
               genres=("sci-fi", "school-life"), tags=("space", "academy"), completion=CompletionStatus.COMPLETED),
        # No stored author name: the author ID ("n-crown-writer") is the name.
        _novel("n-crown", "The Hidden Crown", "03-01", author_name=None,
               genres=("fantasy", "mystery"), tags=("politics",), completion=CompletionStatus.HIATUS),
        _novel("n-amber", "amber road", "04-01", author_name="Ash Vale", genres=("romance",)),
        _novel("n-zeta", "Zeta", "05-01", author_name="Quinn Ro"),
        _novel("n-draft", "Dragon Draft", "06-01", author_name="Ash Vale", status=NovelStatus.DRAFT),
        _novel("n-empty", "Dragon Empty", "06-02", author_name="Ash Vale"),
    ]


def _chapter(novel_id: str, order: int, published: str | None) -> Chapter:
    return Chapter(
        NovelId(novel_id),
        ChapterId(f"{novel_id}-{order}"),
        f"Chapter {order}",
        order,
        ChapterStatus.PUBLISHED if published else ChapterStatus.DRAFT,
        _time(published) if published else None,
    )


def catalog_chapters() -> list[Chapter]:
    return [
        _chapter("n-dragon", 1, "03-01"),
        _chapter("n-dragon", 2, "05-01"),
        _chapter("n-dragon", 3, None),
        _chapter("n-star", 1, "02-10"),
        _chapter("n-crown", 1, "04-01"),
        _chapter("n-amber", 1, "06-01"),
        _chapter("n-zeta", 1, "06-01"),
        _chapter("n-draft", 1, "06-01"),
        _chapter("n-empty", 1, None),
    ]


def catalog_favorites() -> list[LibraryEntry]:
    favorites = {"n-dragon": 3, "n-crown": 3, "n-star": 1, "n-draft": 9, "n-empty": 9}
    return [
        LibraryEntry(UserId(f"fan-{index}"), NovelId(novel_id), _time("07-01"))
        for novel_id, count in favorites.items()
        for index in range(count)
    ]


# (query parameters, expected IDs, expected total)
CATALOG_CASES: list[tuple[dict[str, str], list[str], int]] = [
    ({}, ["n-amber", "n-zeta", "n-dragon", "n-crown", "n-star"], 5),
    ({"sort": "updated"}, ["n-amber", "n-zeta", "n-dragon", "n-crown", "n-star"], 5),
    ({"sort": "popular"}, ["n-dragon", "n-crown", "n-star", "n-amber", "n-zeta"], 5),
    ({"sort": "new"}, ["n-zeta", "n-amber", "n-crown", "n-dragon", "n-star"], 5),
    ({"sort": "title"}, ["n-amber", "n-dragon", "n-star", "n-crown", "n-zeta"], 5),
    ({"q": "dragon"}, ["n-dragon"], 1),
    ({"q": "ASH VALE"}, ["n-amber", "n-dragon"], 2),
    ({"q": "crown-writer"}, ["n-crown"], 1),
    ({"q": "olit"}, ["n-crown"], 1),
    ({"q": "slow burn"}, ["n-dragon"], 1),
    ({"q": "%"}, [], 0),
    ({"q": "_"}, [], 0),
    ({"q": "  "}, ["n-amber", "n-zeta", "n-dragon", "n-crown", "n-star"], 5),
    ({"genre": "fantasy"}, ["n-dragon", "n-crown"], 2),
    ({"genre": "horror"}, [], 0),
    ({"status": "completed"}, ["n-star"], 1),
    ({"status": "hiatus", "genre": "fantasy"}, ["n-crown"], 1),
    ({"q": "e", "genre": "fantasy", "sort": "title"}, ["n-dragon", "n-crown"], 2),
    ({"limit": "2", "offset": "1"}, ["n-zeta", "n-dragon"], 5),
    ({"limit": "2", "offset": "10"}, [], 5),
]

# (query parameters, field named by the 400 response)
INVALID_CATALOG_QUERIES: list[tuple[dict[str, str], str]] = [
    ({"limit": "0"}, "limit"),
    ({"limit": "101"}, "limit"),
    ({"limit": "ten"}, "limit"),
    ({"offset": "-1"}, "offset"),
    ({"offset": "1.5"}, "offset"),
    ({"offset": "100001"}, "offset"),
    ({"offset": "99999999999999999999"}, "offset"),
    ({"sort": "random"}, "sort"),
    ({"status": "done"}, "status"),
    ({"genre": "not-a-genre"}, "genre"),
    ({"q": "x" * 101}, "q"),
]


def list_query(params: dict[str, str]) -> ListNovelsQuery:
    """Build the core query the HTTP layer would build for valid ``params``."""
    text = params.get("q", "").strip() or None
    status = params.get("status")
    sort = params.get("sort")
    return ListNovelsQuery(
        limit=int(params.get("limit", "20")),
        offset=int(params.get("offset", "0")),
        text=text,
        genre=params.get("genre"),
        completion_status=CompletionStatus(status) if status else None,
        sort=CatalogSort(sort) if sort else CatalogSort.UPDATED,
    )


def catalog_ids(body: dict[str, Any]) -> list[str]:
    return [item["id"] for item in body["items"]]
