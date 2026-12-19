from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Sequence

from albedo_novels_core.application.catalog import PortBackedNovelQueries, StaticGenreRepository

from albedo_novels_core.application.ports import (
    Clock,
    ChapterRepository,
    ContentStoragePort,
    GenreRepository,
    IdGenerator,
    LibraryRepository,
    NovelQueries,
    NovelRepository,
)
from albedo_novels_core.domain.catalog import DEFAULT_CATALOG_SORT, CatalogQuery, CatalogSort
from albedo_novels_core.domain.metadata import DEFAULT_GENRES, require_known_genres
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterContent,
    ChapterContentMetadata,
    ChapterId,
    CompletionStatus,
    Genre,
    LibraryEntry,
    LibraryNovel,
    Novel,
    NovelId,
    NovelStats,
    NovelStatus,
    NovelSummary,
    UserContext,
    UserId,
    normalize_isbn,
)


class NotFoundError(Exception):
    """Raised when a requested resource does not exist."""


class ForbiddenError(Exception):
    """Raised when the current user cannot perform an action."""


class ConflictError(Exception):
    """Raised when a resource is in an incompatible state for an action."""


class DuplicateIsbnError(ConflictError):
    """Raised by a novel repository when another novel already uses an ISBN."""

    def __init__(self, isbn: str | None = None) -> None:
        super().__init__("Another novel already uses this ISBN.")
        self.isbn = isbn


def _require_reader(user: UserContext) -> None:
    if not user.is_reader:
        raise ForbiddenError("Reading requires ROLE_USER.")


def _require_editor(user: UserContext) -> None:
    if not user.is_editor:
        raise ForbiddenError("Manuscript access requires ROLE_EDITOR.")


def _load_owned_novel(novels: NovelRepository, user: UserContext, novel_id: NovelId) -> Novel:
    """Load a manuscript the caller authored.

    Another author's novel is reported exactly like a missing one so that
    manuscript IDs do not reveal other writers' work.
    """
    novel = novels.get(novel_id)
    if novel is None or novel.author_id != user.user_id:
        raise NotFoundError("Novel was not found.")
    return novel


@dataclass(frozen=True)
class CreateNovelCommand:
    title: str
    author_id: UserId
    isbn: str | None = None
    synopsis: str = ""
    cover_url: str | None = None
    genres: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    completion_status: CompletionStatus = CompletionStatus.ONGOING


@dataclass(frozen=True)
class UpdateNovelCommand:
    """A partial manuscript update; ``None`` (or a false ``update_*`` flag) keeps a field.

    ``isbn`` and ``cover_url`` are nullable values, so they use explicit
    ``update_isbn`` / ``update_cover_url`` flags to tell "clear" from "keep".
    """

    title: str | None = None
    isbn: str | None = None
    update_isbn: bool = False
    synopsis: str | None = None
    cover_url: str | None = None
    update_cover_url: bool = False
    genres: tuple[str, ...] | None = None
    tags: tuple[str, ...] | None = None
    completion_status: CompletionStatus | None = None


@dataclass(frozen=True)
class ListNovelsQuery:
    """Pagination, filters, and order for novel listings.

    Filters and order apply to the public catalog only; manuscript listings
    use the pagination fields.
    """

    limit: int = 20
    offset: int = 0
    text: str | None = None
    genre: str | None = None
    completion_status: CompletionStatus | None = None
    sort: CatalogSort = DEFAULT_CATALOG_SORT


@dataclass(frozen=True)
class NovelListPage:
    """A single page of novel summaries plus the total count."""

    items: Sequence[NovelSummary]
    total: int
    limit: int
    offset: int


# Default page size when the caller does not provide one. Kept conservative
# because /novels is the public listing endpoint and the request is
# intentionally simple for this first cut.
DEFAULT_LIST_LIMIT = 20
MAX_LIST_LIMIT = 100


class NovelUseCases:
    def __init__(
        self,
        novels: NovelRepository,
        library: LibraryRepository,
        ids: IdGenerator,
        clock: Clock,
        chapters: ChapterRepository | None = None,
        queries: NovelQueries | None = None,
        genres: GenreRepository | None = None,
    ) -> None:
        self._novels = novels
        self._library = library
        self._ids = ids
        self._clock = clock
        self._chapters = chapters
        self._queries = queries if queries is not None else PortBackedNovelQueries(novels, chapters, library)
        self._genres = genres if genres is not None else StaticGenreRepository(DEFAULT_GENRES)

    def list_genres(self, user: UserContext) -> list[Genre]:
        """Any signed-in caller may read the allowed genres."""
        return self._genres.list_genres()

    def create_novel(self, user: UserContext, command: CreateNovelCommand) -> NovelSummary:
        _require_editor(user)
        self._require_known_genres(command.genres)
        now = self._clock.utcnow_iso()
        novel = Novel(
            id=NovelId(self._ids.new_id()),
            title=command.title,
            author_id=command.author_id,
            status=NovelStatus.DRAFT,
            created_at=now,
            updated_at=now,
            isbn=normalize_isbn(command.isbn),
            last_modified_user_id=user.user_id,
            synopsis=command.synopsis,
            cover_url=command.cover_url,
            genres=tuple(command.genres),
            tags=tuple(command.tags),
            completion_status=command.completion_status,
            author_name=user.display_name,
        )
        return self._with_stats(self._novels.save(novel))

    def update_manuscript(self, user: UserContext, novel_id: NovelId, command: UpdateNovelCommand) -> NovelSummary:
        """Update an owned manuscript's metadata, before or after publication.

        The publication status is not editable here; it changes only when a
        chapter is published. The author name is refreshed from the token.
        """
        _require_editor(user)
        novel = _load_owned_novel(self._novels, user, novel_id)
        if command.genres is not None:
            self._require_known_genres(command.genres)
        updated = replace(
            novel,
            title=command.title if command.title is not None else novel.title,
            isbn=normalize_isbn(command.isbn) if command.update_isbn else novel.isbn,
            synopsis=command.synopsis if command.synopsis is not None else novel.synopsis,
            cover_url=command.cover_url if command.update_cover_url else novel.cover_url,
            genres=tuple(command.genres) if command.genres is not None else novel.genres,
            tags=tuple(command.tags) if command.tags is not None else novel.tags,
            completion_status=(
                command.completion_status if command.completion_status is not None else novel.completion_status
            ),
            author_name=user.display_name,
            updated_at=self._clock.utcnow_iso(),
            last_modified_user_id=user.user_id,
        )
        return self._with_stats(self._novels.save(updated))

    def add_favorite(self, user: UserContext, novel_id: NovelId) -> LibraryEntry:
        _require_reader(user)
        summary = self._queries.summaries([novel_id]).get(novel_id)
        if summary is None or not summary.is_publicly_visible:
            raise NotFoundError("Novel was not found.")

        entry = LibraryEntry(
            user_id=user.user_id,
            novel_id=summary.novel.id,
            created_at=self._clock.utcnow_iso(),
        )
        return self._library.save(entry)

    def remove_favorite(self, user: UserContext, novel_id: NovelId) -> None:
        """Remove this user's favorite, treating an absent entry as success."""
        _require_reader(user)
        self._library.delete(user.user_id, novel_id)

    def list_library(self, user: UserContext) -> list[LibraryNovel]:
        """Return this user's publicly readable favorites in repository order.

        Library rows can outlive a novel or lose public visibility, so those
        rows are intentionally omitted from the view.
        """
        _require_reader(user)
        entries = self._library.list_by_user(user.user_id)
        summaries = self._queries.summaries([entry.novel_id for entry in entries])
        items: list[LibraryNovel] = []
        for entry in entries:
            summary = summaries.get(entry.novel_id)
            if summary is not None and summary.is_publicly_visible:
                items.append(LibraryNovel(summary=summary, favorited_at=entry.created_at))
        return items

    def list_novels(self, user: UserContext, query: ListNovelsQuery) -> NovelListPage:
        """Search the public catalog: published novels with a published chapter."""
        _require_reader(user)
        limit, offset = _normalize_pagination(query.limit, query.offset)
        if query.genre is not None:
            self._require_known_genres([query.genre], field="genre")
        text = query.text.strip() if query.text else None
        page = self._queries.search_catalog(
            CatalogQuery(
                text=text or None,
                genre=query.genre,
                completion_status=query.completion_status,
                sort=query.sort,
                limit=limit,
                offset=offset,
            )
        )
        return NovelListPage(items=list(page.items), total=page.total, limit=limit, offset=offset)

    def get_novel(self, user: UserContext, novel_id: NovelId) -> NovelSummary:
        _require_reader(user)
        summary = self._queries.summaries([novel_id]).get(novel_id)
        if summary is None or not summary.is_publicly_visible:
            raise NotFoundError("Novel was not found.")
        return summary

    def list_manuscripts(self, user: UserContext, query: ListNovelsQuery) -> NovelListPage:
        _require_editor(user)
        limit, offset = _normalize_pagination(query.limit, query.offset)
        manuscripts = self._novels.list_by_author(user.user_id)
        page = manuscripts[offset : offset + limit]
        stats = self._queries.summaries([novel.id for novel in page])
        return NovelListPage(
            items=[
                NovelSummary(novel, stats[novel.id].stats if novel.id in stats else NovelStats())
                for novel in page
            ],
            total=len(manuscripts),
            limit=limit,
            offset=offset,
        )

    def get_manuscript(self, user: UserContext, novel_id: NovelId) -> NovelSummary:
        _require_editor(user)
        return self._with_stats(_load_owned_novel(self._novels, user, novel_id))

    def _with_stats(self, novel: Novel) -> NovelSummary:
        found = self._queries.summaries([novel.id]).get(novel.id)
        return NovelSummary(novel, found.stats if found is not None else NovelStats())

    def _require_known_genres(self, slugs: Sequence[str], field: str = "genres") -> None:
        if slugs:
            require_known_genres(slugs, self._genres.list_genres(), field)


class ChapterContentUseCases:
    """Authorize and coordinate versioned chapter body storage."""

    def __init__(
        self,
        novels: NovelRepository,
        content: ContentStoragePort,
        clock: Clock,
        chapters: ChapterRepository | None = None,
    ) -> None:
        self._novels = novels
        self._content = content
        self._clock = clock
        self._chapters = chapters

    def get_latest(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> ChapterContent:
        self._authorize_public_read(user, novel_id, chapter_id)
        content = self._content.get_latest(novel_id, chapter_id)
        if content is None:
            raise NotFoundError("Chapter content was not found.")
        return content

    def get_version(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId, version: int) -> ChapterContent:
        self._authorize_public_read(user, novel_id, chapter_id)
        content = self._content.get_version(novel_id, chapter_id, version)
        if content is None:
            raise NotFoundError("Chapter content was not found.")
        return content

    def list_versions(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> list[ChapterContentMetadata]:
        self._authorize_public_read(user, novel_id, chapter_id)
        return self._content.list_versions(novel_id, chapter_id)

    def get_manuscript_latest(
        self,
        user: UserContext,
        novel_id: NovelId,
        chapter_id: ChapterId,
    ) -> ChapterContent:
        self._authorize_manuscript(user, novel_id, chapter_id)
        content = self._content.get_latest(novel_id, chapter_id)
        if content is None:
            raise NotFoundError("Chapter content was not found.")
        return content

    def get_manuscript_version(
        self,
        user: UserContext,
        novel_id: NovelId,
        chapter_id: ChapterId,
        version: int,
    ) -> ChapterContent:
        self._authorize_manuscript(user, novel_id, chapter_id)
        content = self._content.get_version(novel_id, chapter_id, version)
        if content is None:
            raise NotFoundError("Chapter content was not found.")
        return content

    def list_manuscript_versions(
        self,
        user: UserContext,
        novel_id: NovelId,
        chapter_id: ChapterId,
    ) -> list[ChapterContentMetadata]:
        self._authorize_manuscript(user, novel_id, chapter_id)
        return self._content.list_versions(novel_id, chapter_id)

    def write(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId, body: str) -> ChapterContent:
        self._authorize_manuscript(user, novel_id, chapter_id)
        current = self._content.get_latest(novel_id, chapter_id)
        version = current.version + 1 if current is not None else 1
        return self._content.save(ChapterContent(
            novel_id=novel_id,
            chapter_id=chapter_id,
            version=version,
            body=body,
            created_at=self._clock.utcnow_iso(),
            created_by=user.user_id,
        ))

    def _authorize_public_read(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> None:
        _require_reader(user)
        novel = self._load_novel(novel_id)
        if novel.status != NovelStatus.PUBLISHED or self._chapters is None:
            raise NotFoundError("Chapter was not found.")
        chapters = self._chapters.list_by_novel(novel_id)
        chapter = next((item for item in chapters if item.chapter_id == chapter_id), None)
        if chapter is None or not chapter.is_published:
            raise NotFoundError("Chapter was not found.")

    def _authorize_manuscript(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> None:
        _require_editor(user)
        _load_owned_novel(self._novels, user, novel_id)
        if self._chapters is None:
            raise NotFoundError("Chapter was not found.")
        chapters = self._chapters.list_by_novel(novel_id)
        if not any(chapter.chapter_id == chapter_id for chapter in chapters):
            raise NotFoundError("Chapter was not found.")

    def _load_novel(self, novel_id: NovelId) -> Novel:
        novel = self._novels.get(novel_id)
        if novel is None:
            raise NotFoundError("Novel was not found.")
        return novel


class ChapterMetadataUseCases:
    """Authorize and coordinate chapter navigation metadata."""

    def __init__(
        self,
        novels: NovelRepository,
        chapters: ChapterRepository,
        ids: IdGenerator,
        content: ContentStoragePort | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._novels = novels
        self._chapters = chapters
        self._ids = ids
        self._content = content
        self._clock = clock

    def list_chapters(self, user: UserContext, novel_id: NovelId) -> list[Chapter]:
        _require_reader(user)
        novel = self._load_novel(novel_id)
        chapters = self._chapters.list_by_novel(novel_id)
        if novel.status != NovelStatus.PUBLISHED or not any(chapter.is_published for chapter in chapters):
            raise NotFoundError("Novel was not found.")
        return [chapter for chapter in chapters if chapter.is_published]

    def list_manuscript_chapters(self, user: UserContext, novel_id: NovelId) -> list[Chapter]:
        _require_editor(user)
        _load_owned_novel(self._novels, user, novel_id)
        return self._chapters.list_by_novel(novel_id)

    def create_chapter(self, user: UserContext, novel_id: NovelId, title: str) -> Chapter:
        _require_editor(user)
        _load_owned_novel(self._novels, user, novel_id)

        existing = self._chapters.list_by_novel(novel_id)
        chapter = Chapter(
            novel_id=novel_id,
            chapter_id=ChapterId(self._ids.new_id()),
            title=title,
            display_order=max((item.display_order for item in existing), default=0) + 1,
        )
        return self._chapters.save(chapter)

    def publish_chapter(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> Chapter:
        _require_editor(user)
        novel = _load_owned_novel(self._novels, user, novel_id)
        chapters = self._chapters.list_by_novel(novel_id)
        chapter = next((item for item in chapters if item.chapter_id == chapter_id), None)
        if chapter is None:
            raise NotFoundError("Chapter was not found.")
        if chapter.is_published:
            raise ConflictError("Chapter is already published.")
        if self._content is None or self._clock is None:
            raise RuntimeError("Chapter publication dependencies are not configured.")
        if self._content.get_latest(novel_id, chapter_id) is None:
            raise ConflictError("Save chapter content before publishing it.")

        # Publishing any chapter makes the book public and counts as a novel
        # update, so catalog "updated" ordering and updatedAt move together.
        now = self._clock.utcnow_iso()
        if novel.status != NovelStatus.PUBLISHED:
            self._novels.save(novel.publish(updated_at=now, last_modified_user_id=user.user_id))
        else:
            self._novels.save(novel.touch(updated_at=now, last_modified_user_id=user.user_id))
        return self._chapters.save(chapter.publish(published_at=now))

    def _load_novel(self, novel_id: NovelId) -> Novel:
        novel = self._novels.get(novel_id)
        if novel is None:
            raise NotFoundError("Novel was not found.")
        return novel


def _normalize_pagination(limit: int, offset: int) -> tuple[int, int]:
    if limit <= 0:
        limit = DEFAULT_LIST_LIMIT
    if limit > MAX_LIST_LIMIT:
        limit = MAX_LIST_LIMIT
    if offset < 0:
        offset = 0
    return limit, offset
