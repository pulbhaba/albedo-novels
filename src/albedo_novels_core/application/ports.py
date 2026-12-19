from __future__ import annotations

from contextlib import AbstractContextManager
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
    ReadingProgress,
    ReadingState,
    UserId,
)


class ContentStoragePort(Protocol):
    """Persist and retrieve chapter body versions.

    ``save`` creates a version or replaces it in place. The use cases only
    replace the latest version while it is an unpublished draft, so published
    versions are never changed.
    """

    def save(self, content: ChapterContent) -> ChapterContent:
        ...

    def get_latest(self, novel_id: NovelId, chapter_id: ChapterId) -> ChapterContent | None:
        ...

    def get_version(self, novel_id: NovelId, chapter_id: ChapterId, version: int) -> ChapterContent | None:
        ...

    def list_versions(self, novel_id: NovelId, chapter_id: ChapterId) -> list[ChapterContentMetadata]:
        ...

    def delete_chapter(self, novel_id: NovelId, chapter_id: ChapterId) -> None:
        """Remove every version of one chapter; missing content is not an error."""

    def delete_novel(self, novel_id: NovelId) -> None:
        """Remove every version of every chapter of one novel."""


class ChapterRepository(Protocol):
    """Persist chapter metadata independently of chapter bodies.

    ``display_order`` is unique per novel and kept contiguous from 1.
    """

    def save(self, chapter: Chapter) -> Chapter:
        """Insert or update one chapter, keeping its display order."""

    def create(self, chapter: Chapter) -> Chapter:
        """Insert a new chapter at the end of its novel.

        The repository assigns ``display_order`` (last + 1) safely under
        concurrent creation and returns the stored chapter.
        """

    def get(self, novel_id: NovelId, chapter_id: ChapterId, for_update: bool = False) -> Chapter | None:
        """Load one chapter of a novel; ``for_update`` locks it for the current transaction."""

    def list_by_novel(self, novel_id: NovelId) -> list[Chapter]:
        ...

    def delete(self, novel_id: NovelId, chapter_id: ChapterId) -> None:
        """Delete one chapter and renumber the rest contiguously, atomically."""

    def reorder(self, novel_id: NovelId, chapter_ids: Sequence[ChapterId]) -> None:
        """Set display orders 1..n in the given order, atomically.

        ``chapter_ids`` must be a permutation of the novel's chapters.
        """

    def delete_by_novel(self, novel_id: NovelId) -> None:
        """Delete every chapter of one novel."""

    def initialize_versions(
        self,
        novel_id: NovelId,
        chapter_id: ChapterId,
        latest_version: int,
        published_version: int | None,
        word_count: int,
    ) -> bool:
        """Set the version columns and word count of a chapter whose ``latest_version`` is unset.

        A conditional update that leaves every other column alone; returns
        whether a row changed.
        """

    def list_unreconciled(self, limit: int) -> list[Chapter]:
        """Return up to ``limit`` chapters whose ``latest_version`` is unset."""

    def initialize_published_word_count(self, novel_id: NovelId, chapter_id: ChapterId, word_count: int) -> bool:
        """Set the published word count of a published chapter whose count is unset.

        A conditional update of that column only; returns whether a row changed.
        """

    def list_missing_published_word_count(self, limit: int) -> list[Chapter]:
        """Return up to ``limit`` published chapters whose published word count is unset."""


class UnitOfWork(Protocol):
    """Group repository writes into one transaction where the store supports it."""

    def atomic(self) -> AbstractContextManager[None]:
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

    def delete(self, novel_id: NovelId) -> None:
        """Delete a novel together with its stored chapters, classifications, and favorites."""


class LibraryRepository(Protocol):
    def save(self, entry: object) -> object:
        """Persist and return a library entry."""

    def delete(self, user_id: UserId, novel_id: NovelId) -> None:
        """Remove one library entry if it exists."""

    def list_by_user(self, user_id: UserId) -> list[object]:
        """List library entries for one user."""

    def count_by_novel(self, novel_id: NovelId) -> int:
        """Count the users who have favorited a novel."""

    def delete_by_novel(self, novel_id: NovelId) -> None:
        """Remove every user's favorite of one novel."""

    def contains(self, user_id: UserId, novel_id: NovelId) -> bool:
        """Whether one user has favorited one novel."""


class ReadingProgressRepository(Protocol):
    """One reading position per user and novel."""

    def save(self, progress: ReadingProgress) -> ReadingProgress:
        """Insert or replace the user's progress in the novel (last write wins)."""

    def get(self, user_id: UserId, novel_id: NovelId) -> ReadingProgress | None:
        ...

    def delete_by_novel(self, novel_id: NovelId) -> None:
        """Remove every user's progress in one novel."""

    def delete_by_chapter(self, novel_id: NovelId, chapter_id: ChapterId) -> None:
        """Remove every user's progress that points at one chapter."""


class ReadingQueries(Protocol):
    """Read side: one reader's place in novels relative to their published chapters."""

    def reading_states(self, user_id: UserId, novel_ids: Sequence[NovelId]) -> dict[NovelId, ReadingState]:
        """Return a state for every novel among ``novel_ids`` (empty for unknown novels).

        Implementations must not issue a query per novel.
        """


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
