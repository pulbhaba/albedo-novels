from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from albedo_novels_core.application.ports import (
    Clock,
    ChapterRepository,
    ContentStoragePort,
    IdGenerator,
    LibraryRepository,
    NovelRepository,
)
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterContent,
    ChapterContentMetadata,
    ChapterId,
    LibraryEntry,
    LibraryNovel,
    Novel,
    NovelId,
    NovelStatus,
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


@dataclass(frozen=True)
class UpdateNovelCommand:
    title: str | None = None
    isbn: str | None = None
    update_isbn: bool = False


@dataclass(frozen=True)
class ListNovelsQuery:
    """Pagination parameters for the listing use case."""

    limit: int = 20
    offset: int = 0


@dataclass(frozen=True)
class NovelListPage:
    """A single page of novels plus the total count."""

    items: Sequence[Novel]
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
    ) -> None:
        self._novels = novels
        self._library = library
        self._ids = ids
        self._clock = clock
        self._chapters = chapters

    def create_novel(self, user: UserContext, command: CreateNovelCommand) -> Novel:
        _require_editor(user)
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
        )
        return self._novels.save(novel)

    def update_draft(self, user: UserContext, novel_id: NovelId, command: UpdateNovelCommand) -> Novel:
        _require_editor(user)
        novel = _load_owned_novel(self._novels, user, novel_id)
        if novel.status != NovelStatus.DRAFT:
            raise ConflictError("Published novels cannot be updated through the draft update path.")

        updated = novel.update_draft(
            title=command.title,
            isbn=normalize_isbn(command.isbn) if command.update_isbn else novel.isbn,
            updated_at=self._clock.utcnow_iso(),
            last_modified_user_id=user.user_id,
        )
        return self._novels.save(updated)

    def add_favorite(self, user: UserContext, novel_id: NovelId) -> LibraryEntry:
        _require_reader(user)
        novel = self._load_novel(novel_id)
        if not self._is_publicly_visible(novel):
            raise NotFoundError("Novel was not found.")

        entry = LibraryEntry(
            user_id=user.user_id,
            novel_id=novel.id,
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
        items: list[LibraryNovel] = []
        for entry in self._library.list_by_user(user.user_id):
            novel = self._novels.get(entry.novel_id)
            if novel is not None and self._is_publicly_visible(novel):
                items.append(LibraryNovel(novel=novel, favorited_at=entry.created_at))
        return items

    def list_novels(self, user: UserContext, query: ListNovelsQuery) -> NovelListPage:
        _require_reader(user)
        limit, offset = _normalize_pagination(query.limit, query.offset)
        visible = [
            novel for novel in self._novels.list_published()
            if self._has_published_chapter(novel.id)
        ]
        visible.sort(key=lambda novel: (-self._library.count_by_novel(novel.id), novel.id))
        return NovelListPage(
            items=visible[offset : offset + limit],
            total=len(visible),
            limit=limit,
            offset=offset,
        )

    def get_novel(self, user: UserContext, novel_id: NovelId) -> Novel:
        _require_reader(user)
        novel = self._load_novel(novel_id)
        if not self._is_publicly_visible(novel):
            raise NotFoundError("Novel was not found.")
        return novel

    def list_manuscripts(self, user: UserContext, query: ListNovelsQuery) -> NovelListPage:
        _require_editor(user)
        limit, offset = _normalize_pagination(query.limit, query.offset)
        manuscripts = self._novels.list_by_author(user.user_id)
        return NovelListPage(
            items=manuscripts[offset : offset + limit],
            total=len(manuscripts),
            limit=limit,
            offset=offset,
        )

    def get_manuscript(self, user: UserContext, novel_id: NovelId) -> Novel:
        _require_editor(user)
        return _load_owned_novel(self._novels, user, novel_id)

    def _is_publicly_visible(self, novel: Novel) -> bool:
        return (
            novel.status == NovelStatus.PUBLISHED
            and self._has_published_chapter(novel.id)
        )

    def _has_published_chapter(self, novel_id: NovelId) -> bool:
        if self._chapters is None:
            return False
        return any(chapter.is_published for chapter in self._chapters.list_by_novel(novel_id))

    def _load_novel(self, novel_id: NovelId) -> Novel:
        novel = self._novels.get(novel_id)
        if novel is None:
            raise NotFoundError("Novel was not found.")
        return novel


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

        if novel.status != NovelStatus.PUBLISHED:
            self._novels.save(
                novel.publish(
                    updated_at=self._clock.utcnow_iso(),
                    last_modified_user_id=user.user_id,
                )
            )
        return self._chapters.save(chapter.publish())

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
