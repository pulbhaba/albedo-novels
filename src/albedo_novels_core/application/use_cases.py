from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from typing import Sequence

from albedo_novels_core.application.catalog import (
    PortBackedNovelQueries,
    PortBackedReadingQueries,
    StaticGenreRepository,
)

from albedo_novels_core.application.ports import (
    Clock,
    ChapterRepository,
    ContentStoragePort,
    CoverImageStoragePort,
    GenreRepository,
    IdGenerator,
    LibraryRepository,
    NovelQueries,
    NovelRepository,
    ReadingProgressRepository,
    ReadingQueries,
    UnitOfWork,
)
from albedo_novels_core.domain.catalog import DEFAULT_CATALOG_SORT, CatalogQuery, CatalogSort, ModerationQuery
from albedo_novels_core.domain.metadata import (
    DEFAULT_GENRES,
    ValidationError,
    parse_chapter_id,
    parse_genre_name,
    parse_genre_slug,
    parse_reading_position,
    parse_takedown_reason,
    require_known_genres,
)
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterContent,
    ChapterContentMetadata,
    ChapterId,
    CompletionStatus,
    DEFAULT_CHAPTER_TITLE,
    Genre,
    GenreUsage,
    LibraryEntry,
    LibraryNovel,
    Moderation,
    ModerationState,
    Novel,
    NovelId,
    NovelStats,
    NovelStatus,
    NovelDetail,
    NovelSummary,
    ReaderChapter,
    ReadingProgress,
    ReadingProgressView,
    UserContext,
    UserId,
    count_words,
    normalize_isbn,
    published_in_reading_order,
)
from albedo_novels_core.application.errors import (
    ConflictError,
    DuplicateGenreError,
    DuplicateIsbnError,
    ForbiddenError,
    NotFoundError,
)


def _require_reader(user: UserContext) -> None:
    if not user.is_reader:
        raise ForbiddenError("Reading requires ROLE_USER.")


def _require_editor(user: UserContext) -> None:
    if not user.is_editor:
        raise ForbiddenError("Manuscript access requires ROLE_EDITOR.")


def _require_writer(novels: NovelRepository, user: UserContext) -> None:
    """Authorize a manuscript write and bring the caller's pen name up to date.

    Every novel of the caller whose stored ``author_name`` differs from the
    token's ``name`` claim is renamed in one update, so a pen-name change
    reaches existing novels on the writer's next write. It runs before the
    write, so a novel saved later in the same request keeps the new name; a
    token without a usable name changes nothing.
    """
    _require_editor(user)
    pen_name = user.pen_name
    if pen_name is not None:
        novels.rename_author(user.user_id, pen_name)


def _load_owned_novel(
    novels: NovelRepository,
    user: UserContext,
    novel_id: NovelId,
    for_update: bool = False,
) -> Novel:
    """Load a manuscript the caller authored; ``for_update`` locks the novel row.

    Another author's novel is reported exactly like a missing one so that
    manuscript IDs do not reveal other writers' work.
    """
    novel = novels.get(novel_id, for_update=for_update)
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
class SaveProgressCommand:
    """A reading-progress update; ``position`` is a scroll fraction from 0 to 1, or ``None``."""

    chapter_id: str
    position: float | None = None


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
        content: ContentStoragePort | None = None,
        uow: UnitOfWork | None = None,
        progress: ReadingProgressRepository | None = None,
        reading: ReadingQueries | None = None,
        covers: CoverImageStoragePort | None = None,
    ) -> None:
        self._novels = novels
        self._content = content
        self._covers = covers
        self._uow = uow if uow is not None else NoTransaction()
        self._library = library
        self._ids = ids
        self._clock = clock
        self._chapters = chapters
        self._queries = queries if queries is not None else PortBackedNovelQueries(novels, chapters, library)
        self._genres = genres if genres is not None else StaticGenreRepository(DEFAULT_GENRES)
        self._progress = progress
        self._reading = reading if reading is not None else PortBackedReadingQueries(chapters, progress)

    def list_genres(self, user: UserContext) -> list[Genre]:
        """Any signed-in caller may read the allowed genres."""
        return self._genres.list_genres()

    def create_novel(self, user: UserContext, command: CreateNovelCommand) -> NovelSummary:
        _require_writer(self._novels, user)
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
        _require_writer(self._novels, user)
        novel = _load_owned_novel(self._novels, user, novel_id)
        if command.genres is not None:
            # A novel keeps a genre retired after it was assigned, so resubmitting it is allowed.
            self._require_known_genres(command.genres, keep=novel.genres)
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

    def delete_manuscript(self, user: UserContext, novel_id: NovelId) -> None:
        """Delete an owned novel with its chapters, chapter content, cover images, and favorites.

        Metadata is removed in one transaction first; content and cover
        storage are cleaned up afterwards, so a failure there leaves only
        unreachable objects behind.
        """
        _require_writer(self._novels, user)
        _load_owned_novel(self._novels, user, novel_id)
        with self._uow.atomic():
            if self._progress is not None:
                self._progress.delete_by_novel(novel_id)
            if self._chapters is not None:
                self._chapters.delete_by_novel(novel_id)
            self._library.delete_by_novel(novel_id)
            self._novels.delete(novel_id)
        if self._content is not None:
            self._content.delete_novel(novel_id)
        if self._covers is not None:
            self._covers.delete_novel(novel_id)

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
        rows are intentionally omitted from the view. Each item carries the
        reader's progress, the latest chapter, and the unread count, loaded
        for the whole library at once.
        """
        _require_reader(user)
        entries = self._library.list_by_user(user.user_id)
        summaries = self._queries.summaries([entry.novel_id for entry in entries])
        visible = [
            (entry, summaries[entry.novel_id])
            for entry in entries
            if entry.novel_id in summaries and summaries[entry.novel_id].is_publicly_visible
        ]
        states = self._reading.reading_states(user.user_id, [entry.novel_id for entry, _ in visible])
        items: list[LibraryNovel] = []
        for entry, summary in visible:
            state = states.get(entry.novel_id)
            if state is None:
                items.append(LibraryNovel(summary=summary, favorited_at=entry.created_at))
            else:
                items.append(LibraryNovel(summary=summary, favorited_at=entry.created_at, reading=state))
        return items

    def list_novels(self, user: UserContext, query: ListNovelsQuery) -> NovelListPage:
        """Search the public catalog: published novels with a published chapter."""
        _require_reader(user)
        limit, offset = _normalize_pagination(query.limit, query.offset)
        if query.genre is not None:
            # Retired genres still classify novels, so old filter links keep working.
            self._require_known_genres([query.genre], field="genre", include_retired=True)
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
        return self._visible_summary(novel_id)

    def get_novel_detail(self, user: UserContext, novel_id: NovelId) -> NovelDetail:
        """The reader view of a novel plus whether the caller favorited it and their progress."""
        summary = self.get_novel(user, novel_id)
        state = self._reading.reading_states(user.user_id, [novel_id]).get(novel_id)
        return NovelDetail(
            summary=summary,
            in_library=self._library.contains(user.user_id, novel_id),
            progress=state.progress if state is not None else None,
        )

    def save_progress(self, user: UserContext, novel_id: NovelId, command: SaveProgressCommand) -> ReadingProgressView:
        """Record where the reader is: a published chapter of a visible novel.

        This is the only reader operation that writes progress; it replaces
        the previous position in the novel (last write wins).
        """
        _require_reader(user)
        chapter_id = ChapterId(parse_chapter_id(command.chapter_id))
        position = parse_reading_position(command.position)
        self._visible_summary(novel_id)
        chapter = self._chapters.get(novel_id, chapter_id) if self._chapters is not None else None
        if chapter is None or not chapter.is_published:
            raise NotFoundError("Chapter was not found.")
        if self._progress is None:
            raise RuntimeError("Reading progress storage is not configured.")
        self._progress.save(ReadingProgress(
            user_id=user.user_id,
            novel_id=novel_id,
            chapter_id=chapter_id,
            position=position,
            updated_at=self._clock.utcnow_iso(),
        ))
        return self._progress_view(user, novel_id)

    def get_progress(self, user: UserContext, novel_id: NovelId) -> ReadingProgressView | None:
        """The reader's progress in a visible novel, or ``None`` before the first read.

        A missing or hidden novel raises ``NotFoundError``. Progress pointing
        at a chapter that is no longer published reads as no progress
        (``None``); it comes back if the chapter is published again.
        """
        _require_reader(user)
        self._visible_summary(novel_id)
        state = self._reading.reading_states(user.user_id, [novel_id]).get(novel_id)
        return state.progress if state is not None else None

    def _progress_view(self, user: UserContext, novel_id: NovelId) -> ReadingProgressView:
        state = self._reading.reading_states(user.user_id, [novel_id]).get(novel_id)
        if state is None or state.progress is None:
            raise NotFoundError("Reading progress was not found.")
        return state.progress

    def _visible_summary(self, novel_id: NovelId) -> NovelSummary:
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

    def _require_known_genres(
        self,
        slugs: Sequence[str],
        field: str = "genres",
        include_retired: bool = False,
        keep: Sequence[str] = (),
    ) -> None:
        """Reject unknown slugs; retired genres count only when included or already kept."""
        if not slugs:
            return
        genres = self._genres.list_genres(include_retired=True)
        allowed = [genre for genre in genres if include_retired or not genre.retired or genre.slug in keep]
        require_known_genres(slugs, allowed, field)


class NoTransaction:
    """A unit of work for stores without transactions: runs the block as is."""

    def atomic(self) -> AbstractContextManager[None]:
        return nullcontext()


@dataclass(frozen=True)
class SaveDraftCommand:
    """A working-draft save; ``title`` ``None`` keeps the current title.

    ``base_updated_at`` is the chapter ``updatedAt`` the client last loaded;
    when given and stale, the save is rejected with a conflict.
    """

    body: str
    title: str | None = None
    base_updated_at: str | None = None


@dataclass(frozen=True)
class ChapterDraft:
    """The author's working draft: chapter metadata plus the latest body."""

    chapter: Chapter
    body: str


@dataclass(frozen=True)
class PublishedChapter:
    """What readers get: chapter metadata, the published body, and navigation.

    ``number`` is the chapter's 1-based position among the published
    chapters; the neighbours are the adjacent published chapters.
    """

    chapter: Chapter
    content: ChapterContent
    number: int = 1
    total_published_chapters: int = 1
    previous_chapter_id: ChapterId | None = None
    next_chapter_id: ChapterId | None = None
    novel_title: str = ""


def _get_chapter(
    chapters: ChapterRepository | None,
    novel_id: NovelId,
    chapter_id: ChapterId,
    for_update: bool = False,
) -> Chapter:
    chapter = chapters.get(novel_id, chapter_id, for_update) if chapters is not None else None
    if chapter is None:
        raise NotFoundError("Chapter was not found.")
    return chapter


def _derived_versions(content: ContentStoragePort | None, chapter: Chapter) -> Chapter:
    """Version tracking for a chapter stored before it existed, computed without writing.

    The latest stored body becomes the working draft; a published chapter
    publishes that version, which is what readers were already shown.
    """
    if not chapter.needs_reconciliation:
        return chapter
    latest = content.get_latest(chapter.novel_id, chapter.chapter_id) if content is not None else None
    version = latest.version if latest is not None else 0
    return replace(
        chapter,
        latest_version=version,
        published_version=version if chapter.is_published else chapter.published_version,
        word_count=count_words(latest.body) if latest is not None else 0,
    )


def _read_view(chapters: ChapterRepository, content: ContentStoragePort | None, chapter: Chapter) -> Chapter:
    """The chapter as read paths see it; read paths never write.

    For a legacy chapter the versions are derived from content storage. A
    writer persists the versions in a committed transaction before it stores
    any newer body, so if a newer body was seen, the re-read row is already
    reconciled and its stored versions win over the derived ones.
    """
    if not chapter.needs_reconciliation:
        return chapter
    derived = _derived_versions(content, chapter)
    current = chapters.get(chapter.novel_id, chapter.chapter_id)
    if current is not None and not current.needs_reconciliation:
        return current
    return derived


def reconcile_chapter_versions(
    chapters: ChapterRepository,
    content: ContentStoragePort | None,
    uow: UnitOfWork,
    novel_id: NovelId,
    chapter_id: ChapterId,
) -> bool:
    """Persist version tracking for one legacy chapter; return whether it changed.

    Runs in its own transaction under the chapter row lock and re-checks after
    locking. Only the version columns and word count are written, and only
    while ``latest_version`` is still unset, so it never overwrites other
    changes and is safe to repeat. Call it outside any other unit of work so
    it commits before a newer body is stored.
    """
    with uow.atomic():
        chapter = chapters.get(novel_id, chapter_id, for_update=True)
        if chapter is None or not chapter.needs_reconciliation:
            return False
        derived = _derived_versions(content, chapter)
        return chapters.initialize_versions(
            novel_id,
            chapter_id,
            derived.latest_version or 0,
            derived.published_version,
            derived.word_count,
        )


def backfill_chapter_versions(
    chapters: ChapterRepository,
    content: ContentStoragePort | None,
    uow: UnitOfWork | None = None,
    batch_size: int = 100,
) -> int:
    """Reconcile every legacy chapter; return how many were updated. Idempotent."""
    unit = uow if uow is not None else NoTransaction()
    updated = 0
    seen: set[tuple[NovelId, ChapterId]] = set()
    while True:
        pending = [
            chapter
            for chapter in chapters.list_unreconciled(batch_size)
            if (chapter.novel_id, chapter.chapter_id) not in seen
        ]
        if not pending:
            return updated
        for chapter in pending:
            seen.add((chapter.novel_id, chapter.chapter_id))
            if reconcile_chapter_versions(chapters, content, unit, chapter.novel_id, chapter.chapter_id):
                updated += 1


def _ensure_reconciled(
    chapters: ChapterRepository,
    content: ContentStoragePort | None,
    uow: UnitOfWork,
    novel_id: NovelId,
    chapter_id: ChapterId,
) -> None:
    """Before a write, persist versions of a legacy chapter in a committed transaction."""
    chapter = _get_chapter(chapters, novel_id, chapter_id)
    if chapter.needs_reconciliation:
        reconcile_chapter_versions(chapters, content, uow, novel_id, chapter_id)


def _published_body_word_count(content: ContentStoragePort | None, chapter: Chapter) -> int:
    """Count the words of the version readers see, read from content storage."""
    version = chapter.visible_published_version
    stored = content.get_version(chapter.novel_id, chapter.chapter_id, version) if content is not None and version else None
    return count_words(stored.body) if stored is not None else 0


def _published_word_count(chapters: ChapterRepository, content: ContentStoragePort | None, chapter: Chapter) -> int:
    """The published body's word count; derived without writing when not yet stored."""
    if chapter.published_word_count is not None:
        return chapter.published_word_count
    return _published_body_word_count(content, _read_view(chapters, content, chapter))


def backfill_published_word_counts(
    chapters: ChapterRepository,
    content: ContentStoragePort | None,
    batch_size: int = 100,
) -> int:
    """Store the published word count of published chapters that lack it; return how many. Idempotent.

    Run after :func:`backfill_chapter_versions` so every chapter has its
    published version. Each write is a conditional update of that column only.
    """
    updated = 0
    seen: set[tuple[NovelId, ChapterId]] = set()
    while True:
        pending = [
            chapter
            for chapter in chapters.list_missing_published_word_count(batch_size)
            if (chapter.novel_id, chapter.chapter_id) not in seen
        ]
        if not pending:
            return updated
        for chapter in pending:
            seen.add((chapter.novel_id, chapter.chapter_id))
            if chapter.needs_reconciliation:
                continue
            words = _published_body_word_count(content, chapter)
            if chapters.initialize_published_word_count(chapter.novel_id, chapter.chapter_id, words):
                updated += 1


def load_published_chapter(
    chapters: ChapterRepository | None,
    content: ContentStoragePort,
    novel: Novel,
    chapter_id: ChapterId,
) -> PublishedChapter:
    """The published body of a published chapter with its navigation; read-only.

    Drafts and missing chapters raise :class:`NotFoundError`; the caller
    decides whether the novel itself may be shown.
    """
    if chapters is None:
        raise NotFoundError("Chapter was not found.")
    chapter = chapters.get(novel.id, chapter_id)
    if chapter is None or not chapter.is_published:
        raise NotFoundError("Chapter was not found.")
    chapter = _read_view(chapters, content, chapter)
    version = chapter.visible_published_version
    stored = content.get_version(novel.id, chapter_id, version) if version else None
    if stored is None:
        raise NotFoundError("Chapter content was not found.")
    published = [item.chapter_id for item in published_in_reading_order(chapters.list_by_novel(novel.id))]
    if chapter_id not in published:
        # Unpublished or deleted while this request was running.
        raise NotFoundError("Chapter was not found.")
    index = published.index(chapter_id)
    return PublishedChapter(
        chapter,
        stored,
        number=index + 1,
        total_published_chapters=len(published),
        previous_chapter_id=published[index - 1] if index > 0 else None,
        next_chapter_id=published[index + 1] if index + 1 < len(published) else None,
        novel_title=novel.title,
    )


def _draft_body(content: ContentStoragePort | None, chapter: Chapter) -> str:
    if not chapter.latest_version or content is None:
        return ""
    stored = content.get_version(chapter.novel_id, chapter.chapter_id, chapter.latest_version)
    return stored.body if stored is not None else ""


class ChapterContentUseCases:
    """Authorize and coordinate chapter bodies: the working draft and the published version."""

    def __init__(
        self,
        novels: NovelRepository,
        content: ContentStoragePort,
        clock: Clock,
        chapters: ChapterRepository | None = None,
        uow: UnitOfWork | None = None,
    ) -> None:
        self._novels = novels
        self._content = content
        self._clock = clock
        self._chapters = chapters
        self._uow = uow if uow is not None else NoTransaction()

    def get_published(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> PublishedChapter:
        """The published body of a published chapter; drafts are hidden from readers."""
        _require_reader(user)
        novel = self._novels.get(novel_id)
        if novel is None or novel.status != NovelStatus.PUBLISHED or novel.is_taken_down:
            raise NotFoundError("Chapter was not found.")
        return load_published_chapter(self._chapters, self._content, novel, chapter_id)

    def get_draft(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> ChapterDraft:
        """The working draft; a chapter without a saved body has an empty one."""
        chapter = self._owned_chapter(user, novel_id, chapter_id)
        return ChapterDraft(chapter, _draft_body(self._content, chapter))

    def get_manuscript_version(
        self,
        user: UserContext,
        novel_id: NovelId,
        chapter_id: ChapterId,
        version: int,
    ) -> ChapterContent:
        self._owned_chapter(user, novel_id, chapter_id)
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
        self._owned_chapter(user, novel_id, chapter_id)
        return self._content.list_versions(novel_id, chapter_id)

    def save_draft(
        self,
        user: UserContext,
        novel_id: NovelId,
        chapter_id: ChapterId,
        command: SaveDraftCommand,
    ) -> ChapterDraft:
        """Save the working draft without touching what readers see.

        Saves coalesce: the latest version is overwritten in place while it is
        unpublished. A new version starts only when there is no stored body
        yet or the latest version has been published. An unchanged body
        writes no content.
        """
        _require_writer(self._novels, user)
        _load_owned_novel(self._novels, user, novel_id)
        assert self._chapters is not None
        _ensure_reconciled(self._chapters, self._content, self._uow, novel_id, chapter_id)
        with self._uow.atomic():
            chapter = _get_chapter(self._chapters, novel_id, chapter_id, for_update=True)
            chapter = _derived_versions(self._content, chapter)
            if command.base_updated_at is not None and command.base_updated_at != chapter.updated_at:
                raise ConflictError("The chapter was changed elsewhere; reload it before saving.")
            now = self._clock.utcnow_iso()
            latest = chapter.latest_version or 0
            current = self._content.get_version(novel_id, chapter_id, latest) if latest else None
            current_body = current.body if current is not None else ""
            version = latest
            if command.body != current_body:
                if chapter.draft_is_frozen:
                    version = latest + 1
                    created_at = now
                else:
                    created_at = current.created_at if current is not None else now
                self._content.save(ChapterContent(
                    novel_id=novel_id,
                    chapter_id=chapter_id,
                    version=version,
                    body=command.body,
                    created_at=created_at,
                    created_by=user.user_id,
                    updated_at=now,
                ))
            updated = self._chapters.save(replace(
                chapter,
                title=command.title if command.title is not None else chapter.title,
                latest_version=version,
                word_count=count_words(command.body),
                updated_at=now,
            ))
        return ChapterDraft(updated, command.body)

    def _owned_chapter(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> Chapter:
        _require_editor(user)
        _load_owned_novel(self._novels, user, novel_id)
        chapter = _get_chapter(self._chapters, novel_id, chapter_id)
        assert self._chapters is not None
        return _read_view(self._chapters, self._content, chapter)


class ChapterMetadataUseCases:
    """Authorize and coordinate chapter metadata and the chapter lifecycle."""

    def __init__(
        self,
        novels: NovelRepository,
        chapters: ChapterRepository,
        ids: IdGenerator,
        content: ContentStoragePort | None = None,
        clock: Clock | None = None,
        uow: UnitOfWork | None = None,
        progress: ReadingProgressRepository | None = None,
    ) -> None:
        self._novels = novels
        self._chapters = chapters
        self._ids = ids
        self._content = content
        self._clock = clock
        self._uow = uow if uow is not None else NoTransaction()
        self._progress = progress

    def list_chapters(self, user: UserContext, novel_id: NovelId) -> list[ReaderChapter]:
        """The published chapters in reading order, numbered from 1; drafts take no number."""
        _require_reader(user)
        novel = self._load_novel(novel_id)
        published = published_in_reading_order(self._chapters.list_by_novel(novel_id))
        if novel.status != NovelStatus.PUBLISHED or novel.is_taken_down or not published:
            raise NotFoundError("Novel was not found.")
        return [
            ReaderChapter(chapter, number, _published_word_count(self._chapters, self._content, chapter))
            for number, chapter in enumerate(published, start=1)
        ]

    def list_manuscript_chapters(self, user: UserContext, novel_id: NovelId) -> list[Chapter]:
        _require_editor(user)
        _load_owned_novel(self._novels, user, novel_id)
        return [_read_view(self._chapters, self._content, chapter) for chapter in self._chapters.list_by_novel(novel_id)]

    def create_chapter(
        self,
        user: UserContext,
        novel_id: NovelId,
        title: str | None = None,
        body: str = "",
    ) -> Chapter:
        """Append a draft chapter; the title defaults and the body may be empty."""
        _require_writer(self._novels, user)
        _load_owned_novel(self._novels, user, novel_id)
        now = self._now()
        chapter_id = ChapterId(self._ids.new_id())
        version = 0
        if body:
            self._require_content().save(ChapterContent(
                novel_id=novel_id,
                chapter_id=chapter_id,
                version=1,
                body=body,
                created_at=now,
                created_by=user.user_id,
                updated_at=now,
            ))
            version = 1
        return self._chapters.create(Chapter(
            novel_id=novel_id,
            chapter_id=chapter_id,
            title=title if title is not None else DEFAULT_CHAPTER_TITLE,
            display_order=0,
            created_at=now,
            updated_at=now,
            word_count=count_words(body),
            latest_version=version,
        ))

    def rename_chapter(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId, title: str) -> Chapter:
        """Change the title; titles are not versioned, so readers see it at once."""
        _require_writer(self._novels, user)
        _load_owned_novel(self._novels, user, novel_id)
        _ensure_reconciled(self._chapters, self._content, self._uow, novel_id, chapter_id)
        with self._uow.atomic():
            chapter = _get_chapter(self._chapters, novel_id, chapter_id, for_update=True)
            chapter = _derived_versions(self._content, chapter)
            return self._chapters.save(replace(chapter, title=title, updated_at=self._now()))

    def publish_chapter(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> Chapter:
        """Publish the working draft, or publish pending changes of a published chapter.

        The first published chapter publishes the novel; every publication
        bumps the novel's ``updatedAt``. Publishing with nothing pending
        changes nothing.
        """
        _require_writer(self._novels, user)
        _load_owned_novel(self._novels, user, novel_id)
        content = self._require_content()
        _ensure_reconciled(self._chapters, content, self._uow, novel_id, chapter_id)
        with self._uow.atomic():
            # Lock the novel row first (as chapter create, delete, and reorder
            # do), then the chapter. The lock serializes this check with an
            # administrator's takedown, which locks the same row: a takedown
            # committed first makes this publish fail, and one that comes later
            # waits for this publish to commit. It also keeps a concurrent
            # metadata edit from being overwritten with a stale copy.
            novel = _load_owned_novel(self._novels, user, novel_id, for_update=True)
            chapter = _get_chapter(self._chapters, novel_id, chapter_id, for_update=True)
            if novel.is_taken_down:
                raise ConflictError(
                    "This novel was taken down by an administrator; chapters cannot be published until it is restored."
                )
            chapter = _derived_versions(content, chapter)
            if not chapter.title.strip():
                raise ValidationError("title", "Give the chapter a title before publishing it.")
            body = _draft_body(content, chapter)
            if not body.strip():
                raise ValidationError("body", "Write the chapter before publishing it.")
            if chapter.is_published and not chapter.has_unpublished_changes:
                return chapter
            now = self._now()
            if novel.status != NovelStatus.PUBLISHED:
                self._novels.save(novel.publish(updated_at=now, last_modified_user_id=user.user_id))
            else:
                self._novels.save(novel.touch(updated_at=now, last_modified_user_id=user.user_id))
            return self._chapters.save(chapter.publish(published_at=now, word_count=count_words(body)))

    def unpublish_chapter(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> Chapter:
        """Hide a chapter from readers, keeping its content; a draft is left as is."""
        _require_writer(self._novels, user)
        _load_owned_novel(self._novels, user, novel_id)
        _ensure_reconciled(self._chapters, self._content, self._uow, novel_id, chapter_id)
        with self._uow.atomic():
            chapter = _get_chapter(self._chapters, novel_id, chapter_id, for_update=True)
            chapter = _derived_versions(self._content, chapter)
            if not chapter.is_published:
                return chapter
            return self._chapters.save(chapter.unpublish(updated_at=self._now()))

    def delete_chapter(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> None:
        """Delete a chapter, readers' progress on it, and its content versions; later chapters move up."""
        _require_writer(self._novels, user)
        _load_owned_novel(self._novels, user, novel_id)
        _get_chapter(self._chapters, novel_id, chapter_id)
        with self._uow.atomic():
            if self._progress is not None:
                self._progress.delete_by_chapter(novel_id, chapter_id)
            self._chapters.delete(novel_id, chapter_id)
        if self._content is not None:
            self._content.delete_chapter(novel_id, chapter_id)

    def reorder_chapters(self, user: UserContext, novel_id: NovelId, chapter_ids: Sequence[str]) -> list[Chapter]:
        """Apply a new order; ``chapter_ids`` must list every chapter exactly once."""
        _require_writer(self._novels, user)
        _load_owned_novel(self._novels, user, novel_id)
        requested = [ChapterId(chapter_id) for chapter_id in chapter_ids]
        if len(set(requested)) != len(requested):
            raise ValidationError("chapterIds", "chapterIds must not contain duplicates.")
        existing = {chapter.chapter_id for chapter in self._chapters.list_by_novel(novel_id)}
        if set(requested) != existing:
            raise ValidationError("chapterIds", "chapterIds must list every chapter of the novel exactly once.")
        self._chapters.reorder(novel_id, requested)
        return self.list_manuscript_chapters(user, novel_id)

    def _require_content(self) -> ContentStoragePort:
        if self._content is None:
            raise RuntimeError("Chapter content storage is not configured.")
        return self._content

    def _now(self) -> str:
        if self._clock is None:
            raise RuntimeError("A clock is not configured.")
        return self._clock.utcnow_iso()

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


def _require_admin(user: UserContext) -> None:
    if not user.is_admin:
        raise ForbiddenError("Moderation requires ROLE_ADMIN.")


@dataclass(frozen=True)
class ModerationNovelsQuery:
    """The administrators' novel list: text search, moderation state, and page."""

    text: str | None = None
    state: ModerationState | None = None
    limit: int = DEFAULT_LIST_LIMIT
    offset: int = 0


@dataclass(frozen=True)
class ModeratedNovel:
    """An ever-published novel as administrators see it: metadata and published chapters only."""

    summary: NovelSummary
    chapters: Sequence[ReaderChapter] = ()

    @property
    def novel(self) -> Novel:
        return self.summary.novel


class ModerationUseCases:
    """Administration: take published novels down and back, and manage genres.

    Every operation needs ``ROLE_ADMIN``, which grants nothing else.
    Administrators see novels that have been published (status
    ``published``), their metadata, and their published chapters; draft-only
    novels, draft chapters, and unpublished bodies are never exposed. Reads
    never write.
    """

    def __init__(
        self,
        novels: NovelRepository,
        chapters: ChapterRepository,
        content: ContentStoragePort,
        clock: Clock,
        queries: NovelQueries | None = None,
        genres: GenreRepository | None = None,
        library: LibraryRepository | None = None,
    ) -> None:
        self._novels = novels
        self._chapters = chapters
        self._content = content
        self._clock = clock
        if queries is None:
            if library is None:
                raise ValueError("Either queries or library is required.")
            queries = PortBackedNovelQueries(novels, chapters, library)
        self._queries = queries
        self._genres = genres if genres is not None else StaticGenreRepository(DEFAULT_GENRES)

    @staticmethod
    def authorize(user: UserContext) -> None:
        """Raise :class:`ForbiddenError` unless the caller is an administrator."""
        _require_admin(user)

    def list_novels(self, user: UserContext, query: ModerationNovelsQuery) -> NovelListPage:
        _require_admin(user)
        limit, offset = _normalize_pagination(query.limit, query.offset)
        text = query.text.strip() if query.text else None
        page = self._queries.search_moderation(
            ModerationQuery(text=text or None, state=query.state, limit=limit, offset=offset)
        )
        return NovelListPage(items=list(page.items), total=page.total, limit=limit, offset=offset)

    def get_novel(self, user: UserContext, novel_id: NovelId) -> ModeratedNovel:
        """The novel with its published chapters in reading order (no drafts)."""
        _require_admin(user)
        summary = self._moderated_summary(novel_id)
        published = published_in_reading_order(self._chapters.list_by_novel(novel_id))
        return ModeratedNovel(
            summary,
            [ReaderChapter(chapter, number) for number, chapter in enumerate(published, start=1)],
        )

    def get_chapter(self, user: UserContext, novel_id: NovelId, chapter_id: ChapterId) -> PublishedChapter:
        """The published body of a published chapter, also while the novel is taken down."""
        _require_admin(user)
        summary = self._moderated_summary(novel_id)
        return load_published_chapter(self._chapters, self._content, summary.novel, chapter_id)

    def take_down(self, user: UserContext, novel_id: NovelId, reason: object) -> NovelSummary:
        """Hide the novel from readers; repeating it replaces the reason, actor, and time."""
        _require_admin(user)
        text = parse_takedown_reason(reason)
        self._moderated_summary(novel_id)
        moderation = Moderation(ModerationState.TAKEN_DOWN, text, user.user_id, self._clock.utcnow_iso())
        if not self._novels.set_moderation(novel_id, moderation):
            raise NotFoundError("Novel was not found.")
        return self._moderated_summary(novel_id)

    def restore(self, user: UserContext, novel_id: NovelId) -> NovelSummary:
        """Show the novel to readers again; a novel that is not taken down is left unchanged."""
        _require_admin(user)
        summary = self._moderated_summary(novel_id)
        if not summary.novel.is_taken_down:
            return summary
        moderation = Moderation(ModerationState.PUBLISHED, None, user.user_id, self._clock.utcnow_iso())
        if not self._novels.set_moderation(novel_id, moderation):
            raise NotFoundError("Novel was not found.")
        return self._moderated_summary(novel_id)

    def list_genres(self, user: UserContext) -> list[GenreUsage]:
        """Every genre, retired ones included, in display order with its novel count."""
        _require_admin(user)
        counts = self._queries.genre_usage()
        return [GenreUsage(genre, counts.get(genre.slug, 0)) for genre in self._genres.list_genres(include_retired=True)]

    def create_genre(self, user: UserContext, slug: object, name: object) -> GenreUsage:
        """Add a genre at the end of the list; the slug can never change afterwards."""
        _require_admin(user)
        genre = Genre(parse_genre_slug(slug), parse_genre_name(name))
        return GenreUsage(self._genres.create(genre), 0)

    def update_genre(
        self,
        user: UserContext,
        slug: str,
        name: object = None,
        retired: bool | None = None,
    ) -> GenreUsage:
        """Rename or retire (or bring back) a genre; ``None`` keeps a field."""
        _require_admin(user)
        genre = self._genres.get(slug)
        if genre is None:
            raise NotFoundError("Genre was not found.")
        updated = replace(
            genre,
            name=parse_genre_name(name) if name is not None else genre.name,
            retired=retired if retired is not None else genre.retired,
        )
        if updated != genre:
            self._genres.update(updated)
        return GenreUsage(updated, self._queries.genre_usage().get(slug, 0))

    def _moderated_summary(self, novel_id: NovelId) -> NovelSummary:
        """An ever-published novel; draft-only and missing novels are not found."""
        summary = self._queries.summaries([novel_id]).get(novel_id)
        if summary is None or summary.novel.status != NovelStatus.PUBLISHED:
            raise NotFoundError("Novel was not found.")
        return summary
