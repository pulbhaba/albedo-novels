from __future__ import annotations

from typing import Mapping, Protocol, Sequence

from albedo_novels_core.domain.models import UserContext


class Authenticator(Protocol):
    """Verify request credentials without coupling the core to a JWT library."""

    def authenticate(self, headers: Mapping[str, object]) -> UserContext:
        ...

from albedo_novels_core.domain.catalog import CatalogPage, CatalogQuery
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterContent,
    ChapterContentMetadata,
    ChapterId,
    Genre,
    Novel,
    NovelId,
    NovelSummary,
    UserId,
)


class ContentStoragePort(Protocol):
    """Persist and retrieve immutable chapter body versions."""

    def save(self, content: ChapterContent) -> ChapterContent:
        ...

    def get_latest(self, novel_id: NovelId, chapter_id: ChapterId) -> ChapterContent | None:
        ...

    def get_version(self, novel_id: NovelId, chapter_id: ChapterId, version: int) -> ChapterContent | None:
        ...

    def list_versions(self, novel_id: NovelId, chapter_id: ChapterId) -> list[ChapterContentMetadata]:
        ...


class ChapterRepository(Protocol):
    """Persist chapter navigation metadata independently of chapter bodies."""

    def save(self, chapter: Chapter) -> Chapter:
        ...

    def list_by_novel(self, novel_id: NovelId) -> list[Chapter]:
        ...


class NovelRepository(Protocol):
    def save(self, novel: Novel) -> Novel:
        """Persist and return a novel."""

    def get(self, novel_id: NovelId) -> Novel | None:
        """Load a novel by ID."""

    def list_published(self) -> list[Novel]:
        """List published novels."""

    def list_by_author(self, author_id: UserId) -> list[Novel]:
        """List novels authored by one user."""

    def list_all(self, limit: int, offset: int) -> list[Novel]:
        """List novels regardless of status, paginated by limit/offset.

        Results are ordered deterministically (newest created first, then by
        stable id) so that a given offset always returns the same items.
        """

    def count_all(self) -> int:
        """Return the total number of novels regardless of status."""


class LibraryRepository(Protocol):
    def save(self, entry: object) -> object:
        """Persist and return a library entry."""

    def delete(self, user_id: UserId, novel_id: NovelId) -> None:
        """Remove one library entry if it exists."""

    def list_by_user(self, user_id: UserId) -> list[object]:
        """List library entries for one user."""

    def count_by_novel(self, novel_id: NovelId) -> int:
        """Count the users who have favorited a novel."""


class NovelQueries(Protocol):
    """Read side: novels together with figures derived from chapters and favorites."""

    def summaries(self, novel_ids: Sequence[NovelId]) -> dict[NovelId, NovelSummary]:
        """Return summaries for the existing novels among ``novel_ids``."""

    def search_catalog(self, query: CatalogQuery) -> CatalogPage:
        """Return one page of publicly visible novels matching ``query``."""


class GenreRepository(Protocol):
    def list_genres(self) -> list[Genre]:
        """Return the allowed genres in display order."""


class IdGenerator(Protocol):
    def new_id(self) -> str:
        """Return a new unique identifier."""


class Clock(Protocol):
    def utcnow_iso(self) -> str:
        """Return the current UTC time in ISO-8601 format."""
