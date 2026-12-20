from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Mapping, Protocol, Sequence

from albedo_novels_core.domain.models import UserContext


class Authenticator(Protocol):
    """Verify request credentials without coupling the core to a JWT library."""

    def authenticate(self, headers: Mapping[str, object]) -> UserContext:
        ...

from albedo_novels_core.domain.catalog import CatalogPage, CatalogQuery, ModerationQuery
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterContent,
    ChapterContentMetadata,
    ChapterId,
    CoverImage,
    Genre,
    Moderation,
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


class CoverImageStoragePort(Protocol):
    """Persist uploaded cover images, one immutable object per novel and content hash."""

    def put(self, novel_id: NovelId, cover: CoverImage, data: bytes) -> None:
        """Store the bytes of one cover; storing the same cover again is harmless."""

    def get(self, novel_id: NovelId, cover: CoverImage) -> bytes | None:
        """Return the stored bytes, or ``None`` when the object is missing."""

    def delete(self, novel_id: NovelId, cover: CoverImage) -> None:
        """Remove one cover; a missing object is not an error."""

    def delete_novel(self, novel_id: NovelId) -> None:
        """Remove every cover of one novel."""


class ImageCodec(Protocol):
    """Decode and re-encode images without coupling the core to an imaging library.

    Both methods raise ``InvalidImageError`` when the bytes are not a valid
    image of ``media_type``.
    """

    def dimensions(self, data: bytes, media_type: str) -> tuple[int, int]:
        """Return ``(width, height)`` read from the image header, before decoding pixels."""

    def reencode(self, data: bytes, media_type: str) -> bytes:
        """Decode the image and encode it again in the same format, without metadata."""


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
        """Persist and return a novel.

        The stored moderation and cover image are kept: ``novel.moderation``
        and ``novel.cover_image`` are written only for a new novel. Use
        :meth:`set_moderation` and :meth:`set_cover_image` to change them.
        """

    def set_moderation(self, novel_id: NovelId, moderation: Moderation) -> bool:
        """Record an administrator decision on one novel, changing nothing else; return whether it exists."""

    def set_cover_image(self, novel_id: NovelId, cover: CoverImage | None) -> bool:
        """Record or clear the uploaded cover of one novel, changing nothing else; return whether it exists."""

    def rename_author(self, author_id: UserId, author_name: str) -> int:
        """Set ``author_name`` on every novel of one author whose stored name differs.

        One conditional update that changes nothing else (``updated_at`` is
        kept); returns the number of novels changed, 0 when all are current.
        """

    def get(self, novel_id: NovelId, for_update: bool = False) -> Novel | None:
        """Load a novel by ID; ``for_update`` locks its row for the current transaction."""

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

    def search_moderation(self, query: ModerationQuery) -> CatalogPage:
        """Return one page of ever-published novels (taken down or not) matching ``query``."""

    def genre_usage(self) -> dict[str, int]:
        """Return the number of novels (any status) per genre slug; unused genres may be absent."""


class GenreRepository(Protocol):
    def list_genres(self, include_retired: bool = False) -> list[Genre]:
        """Return genres in display order; retired genres only when asked."""

    def get(self, slug: str) -> Genre | None:
        ...

    def create(self, genre: Genre) -> Genre:
        """Add a genre at the end of the display order; a taken slug raises ``DuplicateGenreError``."""

    def update(self, genre: Genre) -> Genre:
        """Change the name and retired flag of an existing genre."""


class IdGenerator(Protocol):
    def new_id(self) -> str:
        """Return a new unique identifier."""


class Clock(Protocol):
    def utcnow_iso(self) -> str:
        """Return the current UTC time in ISO-8601 format."""
