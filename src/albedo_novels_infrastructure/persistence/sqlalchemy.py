"""SQLAlchemy persistence adapters for novel metadata and favorites."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
import threading
import time
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Double,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    and_,
    case,
    cast,
    create_engine,
    delete,
    exists,
    false,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, aliased, mapped_column

from albedo_novels_core.application.errors import DuplicateGenreError, DuplicateIsbnError
from albedo_novels_core.domain.catalog import CatalogPage, CatalogQuery, CatalogSort, ModerationQuery
from albedo_novels_core.domain.metadata import ValidationError
from albedo_novels_core.domain.models import (
    COVER_IMAGE_EXTENSIONS,
    Chapter,
    ChapterId,
    ChapterStatus,
    CompletionStatus,
    CoverImage,
    Genre,
    LatestChapter,
    LibraryEntry,
    Moderation,
    ModerationState,
    Novel,
    NovelId,
    NovelStats,
    NovelStatus,
    NovelSummary,
    ReadingProgress,
    ReadingProgressView,
    ReadingState,
    UserId,
    normalize_isbn,
)
from albedo_novels_infrastructure.persistence.migrations import run_migrations


class Base(DeclarativeBase):
    pass


class NovelRow(Base):
    __tablename__ = "novels"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'published')", name="novels_status_check"),
        Index("novels_status_created_idx", "status", "created_at"),
        Index("novels_author_created_idx", "author_id", "created_at"),
        Index("novels_moderation_state_idx", "moderation_state"),
    )
    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    author_id: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)
    isbn: Mapped[str | None] = mapped_column(String(32), nullable=True, unique=True)
    last_modified_user_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    synopsis: Mapped[str | None] = mapped_column(Text, nullable=True)
    cover_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    completion_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=CompletionStatus.ONGOING.value, server_default=CompletionStatus.ONGOING.value
    )
    author_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Administrator decisions; written only by ``set_moderation``.
    moderation_state: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ModerationState.PUBLISHED.value, server_default=ModerationState.PUBLISHED.value
    )
    moderation_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    moderated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    moderated_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The uploaded cover; written only by ``set_cover_image``.
    cover_image_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cover_image_type: Mapped[str | None] = mapped_column(String(32), nullable=True)


class LibraryEntryRow(Base):
    __tablename__ = "library_entries"
    __table_args__ = (Index("library_entries_user_created_idx", "user_id", "created_at"),)
    user_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    novel_id: Mapped[str] = mapped_column(ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)


class ChapterRow(Base):
    __tablename__ = "chapters"
    __table_args__ = (
        UniqueConstraint("novel_id", "display_order", name="chapters_novel_order_unique"),
        CheckConstraint("status IN ('draft', 'published')", name="chapters_status_check"),
        Index("chapters_novel_status_idx", "novel_id", "status"),
    )
    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    novel_id: Mapped[str] = mapped_column(ForeignKey("novels.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    display_order: Mapped[int] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ChapterStatus.DRAFT.value, server_default=ChapterStatus.DRAFT.value
    )
    published_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_published_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    word_count: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    published_version: Mapped[int | None] = mapped_column(nullable=True)
    # NULL marks a row written before versions were tracked; the use cases
    # reconcile it with content storage on first access.
    latest_version: Mapped[int | None] = mapped_column(nullable=True)
    # Words in the published body; NULL while a draft and for published rows
    # stored before it was tracked, until they are backfilled.
    published_word_count: Mapped[int | None] = mapped_column(nullable=True)


class ReadingProgressRow(Base):
    """One reader's position in one novel; removed with its novel or chapter."""

    __tablename__ = "reading_progress"
    __table_args__ = (
        Index("reading_progress_novel_idx", "novel_id"),
        Index("reading_progress_chapter_idx", "chapter_id"),
    )
    user_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    novel_id: Mapped[str] = mapped_column(ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True)
    chapter_id: Mapped[str] = mapped_column(ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[float | None] = mapped_column(Double, nullable=True)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)


class GenreRow(Base):
    __tablename__ = "genres"
    slug: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    display_order: Mapped[int] = mapped_column(nullable=False)
    retired: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())


class NovelGenreRow(Base):
    __tablename__ = "novel_genres"
    __table_args__ = (Index("novel_genres_genre_idx", "genre_slug"),)
    novel_id: Mapped[str] = mapped_column(ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True)
    genre_slug: Mapped[str] = mapped_column(String(40), ForeignKey("genres.slug"), primary_key=True)
    display_order: Mapped[int] = mapped_column(nullable=False)


class NovelTagRow(Base):
    __tablename__ = "novel_tags"
    __table_args__ = (Index("novel_tags_tag_idx", "tag"),)
    novel_id: Mapped[str] = mapped_column(ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True)
    tag: Mapped[str] = mapped_column(String(30), primary_key=True)
    display_order: Mapped[int] = mapped_column(nullable=False)


SessionFactory = Callable[[], Session]


class TransactionalSessions:
    """A session factory with a unit of work.

    Outside :meth:`atomic` every call returns a new session, as a plain
    ``sessionmaker`` does. Inside it, every repository call in the same thread
    shares one session: their ``commit`` only flushes, and the block commits
    once at the end or rolls everything back on an error.
    """

    def __init__(self, factory: SessionFactory) -> None:
        self._factory = factory
        self._local = threading.local()

    def __call__(self) -> Session:
        shared = getattr(self._local, "session", None)
        if shared is None:
            return self._factory()
        return _SharedSession(shared)  # type: ignore[return-value]

    @contextmanager
    def atomic(self) -> Iterator[None]:
        if getattr(self._local, "session", None) is not None:
            yield
            return
        session = self._factory()
        self._local.session = session
        try:
            yield
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            self._local.session = None
            session.close()


class _SharedSession:
    """The session of an enclosing unit of work, as seen by one repository call."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def __enter__(self) -> "_SharedSession":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def commit(self) -> None:
        self._session.flush()

    def close(self) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)


def initialize_database_schema(database_url: str) -> None:
    """Create the configured MySQL database and apply pending schema migrations."""
    url = make_url(database_url)
    if url.get_backend_name() == "mysql":
        if not url.database:
            raise ValueError("The MySQL connection URL must include a database name.")
        server_url = URL.create(
            drivername=url.drivername,
            username=url.username,
            password=url.password,
            host=url.host,
            port=url.port,
            query=url.query,
        )
        server_engine = create_engine(server_url)
        try:
            with server_engine.begin() as connection:
                database = connection.dialect.identifier_preparer.quote(url.database)
                connection.exec_driver_sql(f"CREATE DATABASE IF NOT EXISTS {database}")
        finally:
            server_engine.dispose()

    engine = create_engine(url)
    try:
        run_migrations(engine)
    finally:
        engine.dispose()


class SqlAlchemyNovelRepository:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def save(self, novel: Novel) -> Novel:
        novel = replace(novel, isbn=normalize_isbn(novel.isbn))
        with self._session_factory() as session:
            if self._isbn_taken(session, novel):
                raise DuplicateIsbnError(novel.isbn)
            row = session.get(NovelRow, str(novel.id))
            if row is None:
                row = NovelRow(id=str(novel.id))
                _copy_moderation_to_row(novel.moderation, row)
                _copy_cover_image_to_row(novel.cover_image, row)
                session.add(row)
            _copy_novel_to_row(novel, row)
            # Flush the novel first so the child rows' foreign keys resolve.
            try:
                session.flush()
                _replace_classifications(session, novel)
                session.commit()
            except IntegrityError as error:
                # A concurrent writer can take the ISBN between the check and
                # the commit. Any other constraint failure is a real error.
                session.rollback()
                if self._isbn_taken(session, novel):
                    raise DuplicateIsbnError(novel.isbn) from error
                raise
        return novel

    def set_moderation(self, novel_id: NovelId, moderation: Moderation) -> bool:
        with self._session_factory() as session:
            row = session.get(NovelRow, str(novel_id), with_for_update=True)
            if row is None:
                return False
            _copy_moderation_to_row(moderation, row)
            session.commit()
            return True

    def set_cover_image(self, novel_id: NovelId, cover: CoverImage | None) -> bool:
        with self._session_factory() as session:
            row = session.get(NovelRow, str(novel_id), with_for_update=True)
            if row is None:
                return False
            _copy_cover_image_to_row(cover, row)
            session.commit()
            return True

    def rename_author(self, author_id: UserId, author_name: str) -> int:
        with self._session_factory() as session:
            differs = NovelRow.author_name != author_name
            if session.get_bind().dialect.name == "mysql":
                # MySQL's default collation ignores case and accents; compare
                # bytes so that a case-only pen-name change is applied too.
                differs = cast(NovelRow.author_name, LargeBinary) != cast(literal(author_name), LargeBinary)
            result = session.execute(
                update(NovelRow)
                .where(NovelRow.author_id == str(author_id), or_(NovelRow.author_name.is_(None), differs))
                .values(author_name=author_name)
                .execution_options(synchronize_session=False)
            )
            session.commit()
            return int(result.rowcount or 0)

    @staticmethod
    def _isbn_taken(session: Session, novel: Novel) -> bool:
        if novel.isbn is None:
            return False
        statement = select(NovelRow.id).where(NovelRow.isbn == novel.isbn, NovelRow.id != str(novel.id)).limit(1)
        return session.scalar(statement) is not None

    def get(self, novel_id: NovelId, for_update: bool = False) -> Novel | None:
        """Load a novel; ``for_update`` locks its row (``SELECT ... FOR UPDATE`` on MySQL) and re-reads it."""
        with self._session_factory() as session:
            if for_update:
                row = session.get(NovelRow, str(novel_id), with_for_update=True, populate_existing=True)
            else:
                row = session.get(NovelRow, str(novel_id))
            return _novels_from_rows(session, [row])[0] if row else None

    def list_published(self) -> list[Novel]:
        return self._list(NovelRow.status == NovelStatus.PUBLISHED.value)

    def list_by_author(self, author_id: UserId) -> list[Novel]:
        return self._list(NovelRow.author_id == str(author_id))

    def list_all(self, limit: int, offset: int) -> list[Novel]:
        with self._session_factory() as session:
            rows = session.scalars(select(NovelRow).order_by(NovelRow.created_at.desc(), NovelRow.id.asc()).limit(limit).offset(offset)).all()
            return _novels_from_rows(session, rows)

    def count_all(self) -> int:
        with self._session_factory() as session:
            return int(session.scalar(select(func.count()).select_from(NovelRow)) or 0)

    def delete(self, novel_id: NovelId) -> None:
        """Delete the novel and every row that references it in one transaction.

        Child rows are deleted explicitly so the result does not depend on
        foreign-key enforcement (SQLite does not enforce it by default).
        """
        with self._session_factory() as session:
            # Progress first: it references chapters as well as the novel.
            for table in (ReadingProgressRow, ChapterRow, LibraryEntryRow, NovelGenreRow, NovelTagRow):
                session.execute(delete(table).where(table.novel_id == str(novel_id)))
            session.execute(delete(NovelRow).where(NovelRow.id == str(novel_id)))
            session.commit()

    def _list(self, *criteria: Any) -> list[Novel]:
        with self._session_factory() as session:
            rows = session.scalars(select(NovelRow).where(*criteria).order_by(NovelRow.created_at.desc(), NovelRow.id.asc())).all()
            return _novels_from_rows(session, rows)


class SqlAlchemyNovelQueries:
    """Novel summaries and the public catalog computed with aggregate SQL.

    Chapter and favorite figures come from grouped subqueries joined to the
    novels table, so a page costs one query for novels and figures plus one
    each for genres and tags, regardless of page size.
    """

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def summaries(self, novel_ids: Sequence[NovelId]) -> dict[NovelId, NovelSummary]:
        ids = list(dict.fromkeys(str(novel_id) for novel_id in novel_ids))
        if not ids:
            return {}
        statement, _ = _summary_statement()
        with self._session_factory() as session:
            rows = session.execute(statement.where(NovelRow.id.in_(ids))).all()
            summaries = _summaries_from_rows(session, rows)
        return {summary.novel.id: summary for summary in summaries}

    def search_catalog(self, query: CatalogQuery) -> CatalogPage:
        statement, figures = _summary_statement()
        statement = statement.where(
            NovelRow.status == NovelStatus.PUBLISHED.value,
            NovelRow.moderation_state == ModerationState.PUBLISHED.value,
            figures["published"] > 0,
        )
        if query.genre is not None:
            statement = statement.where(
                exists().where(NovelGenreRow.novel_id == NovelRow.id, NovelGenreRow.genre_slug == query.genre)
            )
        if query.completion_status is not None:
            statement = statement.where(NovelRow.completion_status == query.completion_status.value)
        if query.text:
            pattern = _like_pattern(query.text)
            statement = statement.where(
                or_(
                    func.lower(NovelRow.title).like(pattern, escape=_LIKE_ESCAPE),
                    func.lower(func.coalesce(NovelRow.author_name, NovelRow.author_id)).like(pattern, escape=_LIKE_ESCAPE),
                    exists().where(
                        NovelTagRow.novel_id == NovelRow.id,
                        NovelTagRow.tag.like(pattern, escape=_LIKE_ESCAPE),
                    ),
                )
            )
        latest = func.coalesce(figures["latest"], "")
        first = func.coalesce(figures["first"], "")
        order_by = {
            CatalogSort.POPULAR: (figures["favorites"].desc(), latest.desc(), NovelRow.id.asc()),
            CatalogSort.UPDATED: (latest.desc(), NovelRow.id.asc()),
            CatalogSort.NEW: (first.desc(), NovelRow.created_at.desc(), NovelRow.id.asc()),
            CatalogSort.TITLE: (func.lower(NovelRow.title).asc(), NovelRow.id.asc()),
        }[query.sort]
        with self._session_factory() as session:
            total = int(session.scalar(select(func.count()).select_from(statement.subquery())) or 0)
            rows = session.execute(statement.order_by(*order_by).limit(query.limit).offset(query.offset)).all()
            items = _summaries_from_rows(session, rows)
        return CatalogPage(items=items, total=total)

    def search_moderation(self, query: ModerationQuery) -> CatalogPage:
        statement, _ = _summary_statement()
        statement = statement.where(NovelRow.status == NovelStatus.PUBLISHED.value)
        if query.state is not None:
            statement = statement.where(NovelRow.moderation_state == query.state.value)
        if query.text:
            pattern = _like_pattern(query.text)
            statement = statement.where(
                or_(
                    func.lower(NovelRow.title).like(pattern, escape=_LIKE_ESCAPE),
                    func.lower(func.coalesce(NovelRow.author_name, NovelRow.author_id)).like(pattern, escape=_LIKE_ESCAPE),
                    NovelRow.id == query.text,
                    NovelRow.author_id == query.text,
                )
            )
        with self._session_factory() as session:
            total = int(session.scalar(select(func.count()).select_from(statement.subquery())) or 0)
            rows = session.execute(
                statement.order_by(NovelRow.updated_at.desc(), NovelRow.id.asc()).limit(query.limit).offset(query.offset)
            ).all()
            items = _summaries_from_rows(session, rows)
        return CatalogPage(items=items, total=total)

    def genre_usage(self) -> dict[str, int]:
        with self._session_factory() as session:
            rows = session.execute(
                select(NovelGenreRow.genre_slug, func.count()).group_by(NovelGenreRow.genre_slug)
            ).all()
        return {slug: int(count) for slug, count in rows}


_LIKE_ESCAPE = "!"


def _like_pattern(value: str) -> str:
    escaped = value.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


def _summary_statement():
    """Select novels with chapter and favorite figures from grouped subqueries."""
    is_published = ChapterRow.status == ChapterStatus.PUBLISHED.value
    chapter_figures = (
        select(
            ChapterRow.novel_id.label("novel_id"),
            func.sum(case((is_published, 1), else_=0)).label("published"),
            func.count().label("chapters"),
            func.max(case((is_published, ChapterRow.published_at), else_=None)).label("latest"),
            func.min(case((is_published, ChapterRow.published_at), else_=None)).label("first"),
        )
        .group_by(ChapterRow.novel_id)
        .subquery("chapter_figures")
    )
    favorite_figures = (
        select(LibraryEntryRow.novel_id.label("novel_id"), func.count().label("favorites"))
        .group_by(LibraryEntryRow.novel_id)
        .subquery("favorite_figures")
    )
    figures = {
        "published": func.coalesce(chapter_figures.c.published, 0),
        "chapters": func.coalesce(chapter_figures.c.chapters, 0),
        "latest": chapter_figures.c.latest,
        "first": chapter_figures.c.first,
        "favorites": func.coalesce(favorite_figures.c.favorites, 0),
    }
    statement = (
        select(NovelRow, *(expression.label(name) for name, expression in figures.items()))
        .outerjoin(chapter_figures, chapter_figures.c.novel_id == NovelRow.id)
        .outerjoin(favorite_figures, favorite_figures.c.novel_id == NovelRow.id)
    )
    return statement, figures


def _summaries_from_rows(session: Session, rows: Sequence[Any]) -> list[NovelSummary]:
    novels = _novels_from_rows(session, [row[0] for row in rows])
    summaries: list[NovelSummary] = []
    for novel, row in zip(novels, rows):
        published = int(row.published or 0)
        summaries.append(
            NovelSummary(
                novel=novel,
                stats=NovelStats(
                    published_chapter_count=published,
                    draft_chapter_count=int(row.chapters or 0) - published,
                    latest_chapter_published_at=row.latest,
                    first_chapter_published_at=row.first,
                    favorite_count=int(row.favorites or 0),
                ),
            )
        )
    return summaries


class SqlAlchemyGenreRepository:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def list_genres(self, include_retired: bool = False) -> list[Genre]:
        statement = select(GenreRow).order_by(GenreRow.display_order.asc(), GenreRow.slug.asc())
        if not include_retired:
            statement = statement.where(GenreRow.retired.is_(False))
        with self._session_factory() as session:
            return [_genre_from_row(row) for row in session.scalars(statement).all()]

    def get(self, slug: str) -> Genre | None:
        with self._session_factory() as session:
            row = session.get(GenreRow, slug)
            return _genre_from_row(row) if row is not None else None

    def create(self, genre: Genre) -> Genre:
        """Append the genre; the primary key turns a concurrent duplicate into ``DuplicateGenreError``."""
        with self._session_factory() as session:
            if session.get(GenreRow, genre.slug) is not None:
                raise DuplicateGenreError(genre.slug)
            last = session.scalar(select(func.max(GenreRow.display_order)))
            session.add(GenreRow(slug=genre.slug, name=genre.name, display_order=int(last or 0) + 1, retired=genre.retired))
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise DuplicateGenreError(genre.slug) from error
        return genre

    def update(self, genre: Genre) -> Genre:
        with self._session_factory() as session:
            session.execute(
                update(GenreRow)
                .where(GenreRow.slug == genre.slug)
                .values(name=genre.name, retired=genre.retired)
                .execution_options(synchronize_session=False)
            )
            session.commit()
        return genre


def _genre_from_row(row: GenreRow) -> Genre:
    return Genre(slug=row.slug, name=row.name, retired=bool(row.retired))


class SqlAlchemyLibraryRepository:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def save(self, entry: LibraryEntry) -> LibraryEntry:
        """Add a favorite; repeating it keeps and returns the original entry."""
        with self._session_factory() as session:
            row = session.get(LibraryEntryRow, (str(entry.user_id), str(entry.novel_id)))
            if row is not None:
                return LibraryEntry(UserId(row.user_id), NovelId(row.novel_id), row.created_at)
            session.add(LibraryEntryRow(user_id=str(entry.user_id), novel_id=str(entry.novel_id), created_at=entry.created_at))
            session.commit()
        return entry

    def delete(self, user_id: UserId, novel_id: NovelId) -> None:
        with self._session_factory() as session:
            session.execute(delete(LibraryEntryRow).where(LibraryEntryRow.user_id == str(user_id), LibraryEntryRow.novel_id == str(novel_id)))
            session.commit()

    def list_by_user(self, user_id: UserId) -> list[LibraryEntry]:
        with self._session_factory() as session:
            rows = session.scalars(select(LibraryEntryRow).where(LibraryEntryRow.user_id == str(user_id)).order_by(LibraryEntryRow.created_at.desc(), LibraryEntryRow.novel_id.asc())).all()
            return [LibraryEntry(UserId(row.user_id), NovelId(row.novel_id), row.created_at) for row in rows]

    def count_by_novel(self, novel_id: NovelId) -> int:
        with self._session_factory() as session:
            statement = select(func.count()).select_from(LibraryEntryRow).where(
                LibraryEntryRow.novel_id == str(novel_id)
            )
            return int(session.scalar(statement) or 0)

    def delete_by_novel(self, novel_id: NovelId) -> None:
        with self._session_factory() as session:
            session.execute(delete(LibraryEntryRow).where(LibraryEntryRow.novel_id == str(novel_id)))
            session.commit()

    def contains(self, user_id: UserId, novel_id: NovelId) -> bool:
        with self._session_factory() as session:
            statement = select(LibraryEntryRow.novel_id).where(
                LibraryEntryRow.user_id == str(user_id), LibraryEntryRow.novel_id == str(novel_id)
            )
            return session.scalar(statement) is not None


# Attempts at writing progress when a concurrent first write of the same
# user and novel inserts the row in between.
PROGRESS_SAVE_ATTEMPTS = 2


class SqlAlchemyReadingProgressRepository:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def save(self, progress: ReadingProgress) -> ReadingProgress:
        key = (str(progress.user_id), str(progress.novel_id))
        for attempt in range(1, PROGRESS_SAVE_ATTEMPTS + 1):
            with self._session_factory() as session:
                try:
                    row = session.get(ReadingProgressRow, key)
                    if row is None:
                        row = ReadingProgressRow(user_id=key[0], novel_id=key[1])
                        session.add(row)
                    row.chapter_id = str(progress.chapter_id)
                    row.position = progress.position
                    row.updated_at = progress.updated_at
                    session.commit()
                    return progress
                except IntegrityError:
                    session.rollback()
                    if attempt == PROGRESS_SAVE_ATTEMPTS:
                        raise
        raise AssertionError("unreachable")

    def get(self, user_id: UserId, novel_id: NovelId) -> ReadingProgress | None:
        with self._session_factory() as session:
            row = session.get(ReadingProgressRow, (str(user_id), str(novel_id)))
            return _progress_from_row(row) if row is not None else None

    def delete_by_novel(self, novel_id: NovelId) -> None:
        with self._session_factory() as session:
            session.execute(delete(ReadingProgressRow).where(ReadingProgressRow.novel_id == str(novel_id)))
            session.commit()

    def delete_by_chapter(self, novel_id: NovelId, chapter_id: ChapterId) -> None:
        with self._session_factory() as session:
            session.execute(
                delete(ReadingProgressRow).where(
                    ReadingProgressRow.novel_id == str(novel_id), ReadingProgressRow.chapter_id == str(chapter_id)
                )
            )
            session.commit()


def _progress_from_row(row: ReadingProgressRow) -> ReadingProgress:
    return ReadingProgress(
        user_id=UserId(row.user_id),
        novel_id=NovelId(row.novel_id),
        chapter_id=ChapterId(row.chapter_id),
        position=float(row.position) if row.position is not None else None,
        updated_at=row.updated_at,
    )


class SqlAlchemyReadingQueries:
    """Reading states for many novels with two aggregate queries, regardless of count.

    One query finds each novel's published chapter count and last published
    chapter; the other loads the reader's progress joined to its chapter
    (only while it is published) with the chapter number from a correlated
    count of the published chapters up to it.
    """

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def reading_states(self, user_id: UserId, novel_ids: Sequence[NovelId]) -> dict[NovelId, ReadingState]:
        ids = list(dict.fromkeys(str(novel_id) for novel_id in novel_ids))
        if not ids:
            return {}
        published = ChapterRow.status == ChapterStatus.PUBLISHED.value
        figures = (
            select(
                ChapterRow.novel_id.label("novel_id"),
                func.count().label("published"),
                func.max(ChapterRow.display_order).label("last_order"),
            )
            .where(published, ChapterRow.novel_id.in_(ids))
            .group_by(ChapterRow.novel_id)
            .subquery("published_figures")
        )
        latest_statement = select(
            figures.c.novel_id, figures.c.published, ChapterRow.id, ChapterRow.title, ChapterRow.published_at
        ).join(
            ChapterRow,
            and_(ChapterRow.novel_id == figures.c.novel_id, ChapterRow.display_order == figures.c.last_order),
        )
        current = aliased(ChapterRow, name="current_chapter")
        earlier = aliased(ChapterRow, name="earlier_chapter")
        number = (
            select(func.count())
            .select_from(earlier)
            .where(
                earlier.novel_id == current.novel_id,
                earlier.status == ChapterStatus.PUBLISHED.value,
                earlier.display_order <= current.display_order,
            )
            .correlate(current)
            .scalar_subquery()
        )
        progress_statement = (
            select(ReadingProgressRow, number.label("number"))
            .join(
                current,
                and_(
                    current.id == ReadingProgressRow.chapter_id,
                    current.novel_id == ReadingProgressRow.novel_id,
                    current.status == ChapterStatus.PUBLISHED.value,
                ),
            )
            .where(ReadingProgressRow.user_id == str(user_id), ReadingProgressRow.novel_id.in_(ids))
        )
        with self._session_factory() as session:
            latest = {
                row.novel_id: (int(row.published), LatestChapter(ChapterId(row.id), int(row.published), row.title, row.published_at))
                for row in session.execute(latest_statement)
            }
            progress = {
                row[0].novel_id: ReadingProgressView(_progress_from_row(row[0]), int(row.number))
                for row in session.execute(progress_statement)
            }
        states: dict[NovelId, ReadingState] = {}
        for novel_id in ids:
            count, chapter = latest.get(novel_id, (0, None))
            states[NovelId(novel_id)] = ReadingState(
                published_chapter_count=count, latest_chapter=chapter, progress=progress.get(novel_id)
            )
        return states


# Attempts at appending a chapter when a concurrent writer takes the same
# display order or the database reports a transient lock conflict.
CHAPTER_CREATE_ATTEMPTS = 5


class SqlAlchemyChapterRepository:
    """Chapter metadata with a contiguous, unique display order per novel.

    Writes that change display orders first lock the novel row (``SELECT ...
    FOR UPDATE`` on MySQL; SQLite serializes writers itself), so appends,
    deletes, and reorders of one novel do not interleave.
    """

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def save(self, chapter: Chapter) -> Chapter:
        with self._session_factory() as session:
            row = session.get(ChapterRow, str(chapter.chapter_id))
            if row is None:
                row = ChapterRow(id=str(chapter.chapter_id))
                session.add(row)
            _copy_chapter_to_row(chapter, row)
            session.commit()
        return chapter

    def create(self, chapter: Chapter) -> Chapter:
        for attempt in range(1, CHAPTER_CREATE_ATTEMPTS + 1):
            with self._session_factory() as session:
                try:
                    _lock_novel(session, chapter.novel_id)
                    created = replace(chapter, display_order=self._next_display_order(session, chapter.novel_id))
                    row = ChapterRow(id=str(created.chapter_id))
                    _copy_chapter_to_row(created, row)
                    session.add(row)
                    session.commit()
                    return created
                except (IntegrityError, OperationalError):
                    session.rollback()
                    if attempt == CHAPTER_CREATE_ATTEMPTS:
                        raise
            time.sleep(0.01 * attempt)
        raise AssertionError("unreachable")

    @staticmethod
    def _next_display_order(session: Session, novel_id: NovelId) -> int:
        last = session.scalar(select(func.max(ChapterRow.display_order)).where(ChapterRow.novel_id == str(novel_id)))
        return int(last or 0) + 1

    def get(self, novel_id: NovelId, chapter_id: ChapterId, for_update: bool = False) -> Chapter | None:
        statement = select(ChapterRow).where(ChapterRow.id == str(chapter_id), ChapterRow.novel_id == str(novel_id))
        if for_update:
            statement = statement.with_for_update()
        with self._session_factory() as session:
            row = session.scalars(statement.execution_options(populate_existing=True)).first()
            return _chapter_from_row(row) if row is not None else None

    def list_by_novel(self, novel_id: NovelId) -> list[Chapter]:
        with self._session_factory() as session:
            rows = session.scalars(
                select(ChapterRow)
                .where(ChapterRow.novel_id == str(novel_id))
                .order_by(ChapterRow.display_order.asc(), ChapterRow.id.asc())
                .execution_options(populate_existing=True)
            ).all()
            return [_chapter_from_row(row) for row in rows]

    def delete(self, novel_id: NovelId, chapter_id: ChapterId) -> None:
        with self._session_factory() as session:
            _lock_novel(session, novel_id)
            session.execute(
                delete(ChapterRow).where(ChapterRow.id == str(chapter_id), ChapterRow.novel_id == str(novel_id))
            )
            remaining = _chapter_ids_in_order(session, novel_id)
            _renumber(session, novel_id, remaining)
            session.commit()

    def reorder(self, novel_id: NovelId, chapter_ids: Sequence[ChapterId]) -> None:
        requested = [str(chapter_id) for chapter_id in chapter_ids]
        with self._session_factory() as session:
            _lock_novel(session, novel_id)
            current = _chapter_ids_in_order(session, novel_id)
            if len(requested) != len(current) or set(requested) != set(current):
                session.rollback()
                raise ValidationError("chapterIds", "chapterIds must list every chapter of the novel exactly once.")
            _renumber(session, novel_id, requested)
            session.commit()

    def delete_by_novel(self, novel_id: NovelId) -> None:
        with self._session_factory() as session:
            session.execute(delete(ChapterRow).where(ChapterRow.novel_id == str(novel_id)))
            session.commit()

    def initialize_versions(
        self,
        novel_id: NovelId,
        chapter_id: ChapterId,
        latest_version: int,
        published_version: int | None,
        word_count: int,
    ) -> bool:
        with self._session_factory() as session:
            result = session.execute(
                update(ChapterRow)
                .where(
                    ChapterRow.id == str(chapter_id),
                    ChapterRow.novel_id == str(novel_id),
                    ChapterRow.latest_version.is_(None),
                )
                .values(latest_version=latest_version, published_version=published_version, word_count=word_count)
                .execution_options(synchronize_session=False)
            )
            session.commit()
            return bool(result.rowcount)

    def list_unreconciled(self, limit: int) -> list[Chapter]:
        with self._session_factory() as session:
            rows = session.scalars(
                select(ChapterRow).where(ChapterRow.latest_version.is_(None)).order_by(ChapterRow.id.asc()).limit(limit)
            ).all()
            return [_chapter_from_row(row) for row in rows]

    def initialize_published_word_count(self, novel_id: NovelId, chapter_id: ChapterId, word_count: int) -> bool:
        with self._session_factory() as session:
            result = session.execute(
                update(ChapterRow)
                .where(
                    ChapterRow.id == str(chapter_id),
                    ChapterRow.novel_id == str(novel_id),
                    ChapterRow.status == ChapterStatus.PUBLISHED.value,
                    ChapterRow.published_word_count.is_(None),
                )
                .values(published_word_count=word_count)
                .execution_options(synchronize_session=False)
            )
            session.commit()
            return bool(result.rowcount)

    def list_missing_published_word_count(self, limit: int) -> list[Chapter]:
        with self._session_factory() as session:
            rows = session.scalars(
                select(ChapterRow)
                .where(ChapterRow.status == ChapterStatus.PUBLISHED.value, ChapterRow.published_word_count.is_(None))
                .order_by(ChapterRow.id.asc())
                .limit(limit)
            ).all()
            return [_chapter_from_row(row) for row in rows]


def _lock_novel(session: Session, novel_id: NovelId) -> None:
    session.execute(select(NovelRow.id).where(NovelRow.id == str(novel_id)).with_for_update())


def _chapter_ids_in_order(session: Session, novel_id: NovelId) -> list[str]:
    return list(
        session.scalars(
            select(ChapterRow.id)
            .where(ChapterRow.novel_id == str(novel_id))
            .order_by(ChapterRow.display_order.asc(), ChapterRow.id.asc())
        )
    )


def _renumber(session: Session, novel_id: NovelId, ordered_ids: Sequence[str]) -> None:
    """Set display orders 1..n without breaking ``UNIQUE(novel_id, display_order)``.

    Phase one negates every order (distinct negatives cannot collide with each
    other or with the positives being replaced); phase two writes the final
    positive orders, which are all free by then.
    """
    session.execute(
        update(ChapterRow)
        .where(ChapterRow.novel_id == str(novel_id), ChapterRow.display_order > 0)
        .values(display_order=-ChapterRow.display_order)
        .execution_options(synchronize_session=False)
    )
    for position, chapter_id in enumerate(ordered_ids, start=1):
        session.execute(
            update(ChapterRow)
            .where(ChapterRow.id == chapter_id)
            .values(display_order=position)
            .execution_options(synchronize_session=False)
        )
    session.expire_all()


def _copy_chapter_to_row(chapter: Chapter, row: ChapterRow) -> None:
    row.novel_id = str(chapter.novel_id)
    row.title = chapter.title
    row.display_order = chapter.display_order
    row.status = chapter.status.value
    row.published_at = chapter.published_at
    row.created_at = chapter.created_at
    row.updated_at = chapter.updated_at
    row.last_published_at = chapter.last_published_at
    row.word_count = chapter.word_count
    row.published_version = chapter.published_version
    row.latest_version = chapter.latest_version
    row.published_word_count = chapter.published_word_count


def _chapter_from_row(row: ChapterRow) -> Chapter:
    return Chapter(
        novel_id=NovelId(row.novel_id),
        chapter_id=ChapterId(row.id),
        title=row.title,
        display_order=row.display_order,
        status=ChapterStatus(row.status),
        published_at=row.published_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        last_published_at=row.last_published_at,
        word_count=int(row.word_count or 0),
        published_version=row.published_version,
        latest_version=row.latest_version,
        published_word_count=row.published_word_count,
    )


def _copy_novel_to_row(novel: Novel, row: NovelRow) -> None:
    row.title = novel.title
    row.author_id = str(novel.author_id)
    row.status = novel.status.value
    row.created_at = novel.created_at
    row.updated_at = novel.updated_at
    row.isbn = novel.isbn
    row.last_modified_user_id = str(novel.last_modified_user_id) if novel.last_modified_user_id else None
    row.synopsis = novel.synopsis
    row.cover_url = novel.cover_url
    row.completion_status = novel.completion_status.value
    row.author_name = novel.author_name


def _copy_moderation_to_row(moderation: Moderation, row: NovelRow) -> None:
    row.moderation_state = moderation.state.value
    row.moderation_reason = moderation.reason
    row.moderated_by = str(moderation.actor_id) if moderation.actor_id is not None else None
    row.moderated_at = moderation.at


def _copy_cover_image_to_row(cover: CoverImage | None, row: NovelRow) -> None:
    row.cover_image_hash = cover.hash if cover is not None else None
    row.cover_image_type = cover.media_type if cover is not None else None


def _cover_image_from_row(row: NovelRow) -> CoverImage | None:
    if not row.cover_image_hash or row.cover_image_type not in COVER_IMAGE_EXTENSIONS:
        return None
    return CoverImage(row.cover_image_hash, row.cover_image_type)


def _replace_classifications(session: Session, novel: Novel) -> None:
    session.execute(delete(NovelGenreRow).where(NovelGenreRow.novel_id == str(novel.id)))
    session.execute(delete(NovelTagRow).where(NovelTagRow.novel_id == str(novel.id)))
    session.add_all(
        NovelGenreRow(novel_id=str(novel.id), genre_slug=slug, display_order=index)
        for index, slug in enumerate(novel.genres, start=1)
    )
    session.add_all(
        NovelTagRow(novel_id=str(novel.id), tag=tag, display_order=index)
        for index, tag in enumerate(novel.tags, start=1)
    )


def _novels_from_rows(session: Session, rows: Sequence[NovelRow]) -> list[Novel]:
    """Map rows to novels, loading genres and tags with one query each."""
    ids = [row.id for row in rows]
    genres: dict[str, list[str]] = {novel_id: [] for novel_id in ids}
    tags: dict[str, list[str]] = {novel_id: [] for novel_id in ids}
    if ids:
        for novel_id, slug in session.execute(
            select(NovelGenreRow.novel_id, NovelGenreRow.genre_slug)
            .where(NovelGenreRow.novel_id.in_(ids))
            .order_by(NovelGenreRow.novel_id, NovelGenreRow.display_order)
        ):
            genres[novel_id].append(slug)
        for novel_id, tag in session.execute(
            select(NovelTagRow.novel_id, NovelTagRow.tag)
            .where(NovelTagRow.novel_id.in_(ids))
            .order_by(NovelTagRow.novel_id, NovelTagRow.display_order)
        ):
            tags[novel_id].append(tag)
    return [_novel_from_row(row, tuple(genres[row.id]), tuple(tags[row.id])) for row in rows]


def _novel_from_row(row: NovelRow, genres: tuple[str, ...] = (), tags: tuple[str, ...] = ()) -> Novel:
    return Novel(
        id=NovelId(row.id), title=row.title, author_id=UserId(row.author_id), status=NovelStatus(row.status),
        created_at=row.created_at, updated_at=row.updated_at, isbn=row.isbn,
        last_modified_user_id=UserId(row.last_modified_user_id) if row.last_modified_user_id else None,
        synopsis=row.synopsis or "",
        cover_url=row.cover_url,
        genres=genres,
        tags=tags,
        completion_status=CompletionStatus(row.completion_status or CompletionStatus.ONGOING.value),
        author_name=row.author_name,
        moderation=Moderation(
            state=ModerationState(row.moderation_state or ModerationState.PUBLISHED.value),
            reason=row.moderation_reason,
            actor_id=UserId(row.moderated_by) if row.moderated_by else None,
            at=row.moderated_at,
        ),
        cover_image=_cover_image_from_row(row),
    )
